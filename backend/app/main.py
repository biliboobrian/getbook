import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi import Path as PathParam
from fastapi.staticfiles import StaticFiles

from .config import get_settings
from .fuzzy import rerank
from .merge import merge
from .models import DescriptionResponse, SearchResponse
from .sources import bnf, google, openlibrary
from .utils import TTLCache, looks_like_isbn

log = logging.getLogger("getbook")
settings = get_settings()
cache = TTLCache(settings.cache_ttl)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.http = httpx.AsyncClient(
        timeout=settings.request_timeout,
        headers={"User-Agent": settings.user_agent},
        follow_redirects=True,
    )
    yield
    await app.state.http.aclose()


app = FastAPI(title="getbook", version="0.1.0", lifespan=lifespan)


@app.get("/api/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/books", response_model=SearchResponse)
async def search_books(
    request: Request,
    q: Annotated[str, Query(min_length=1, max_length=300, description="Titre, auteur ou ISBN")],
    lang: Annotated[str | None, Query(max_length=5, description="Langue (ex. fr), vide = toutes")] = "fr",
    page: Annotated[int, Query(ge=1, le=20)] = 1,
    limit: Annotated[int, Query(ge=1, le=40)] = 20,
) -> SearchResponse:
    q = q.strip()
    lang = lang or None
    key = (q.lower(), lang, page, limit)
    if cached := cache.get(key):
        return cached

    isbn = looks_like_isbn(q)
    client: httpx.AsyncClient = request.app.state.http
    names = ["Google Books", "BnF", "Open Library"]
    results = await asyncio.gather(
        google.search(client, q, isbn, lang, page, limit, settings.google_books_api_key),
        bnf.search(client, q, isbn, lang, page, limit),
        openlibrary.search(client, q, isbn, lang, page, limit),
        return_exceptions=True,
    )
    lists, errors = [], []
    for name, res in zip(names, results):
        if isinstance(res, BaseException):
            log.warning("%s en erreur : %r", name, res)
            errors.append(f"{name} indisponible")
        else:
            lists.append(res)
    if not lists:
        raise HTTPException(status_code=502, detail="Aucune source disponible")

    books = merge(*lists)
    if not isbn:
        books = rerank(books, q)
    response = SearchResponse(query=q, books=books, errors=errors)
    if not errors:
        cache.set(key, response)
    return response


@app.get("/api/openlibrary/works/{work}/description", response_model=DescriptionResponse)
async def work_description(
    request: Request, work: Annotated[str, PathParam(pattern=r"^OL\d+W$")],
) -> DescriptionResponse:
    try:
        desc = await openlibrary.work_description(request.app.state.http, work)
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail="Open Library indisponible") from exc
    return DescriptionResponse(work=work, description=desc)


# Front compilé (PWA) servi à la racine, après les routes /api
static = Path(settings.static_dir)
if static.is_dir():
    app.mount("/", StaticFiles(directory=static, html=True), name="front")
