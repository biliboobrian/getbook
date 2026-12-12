import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi import Path as PathParam
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from .config import get_settings
from .fuzzy import rerank
from .merge import add_isbn_covers, merge
from .models import Book, DescriptionResponse, SearchResponse
from .sources import bnf, google, openlibrary, sudoc, wikipedia
from .utils import SourcePaused, TTLCache, looks_like_isbn

log = logging.getLogger("getbook")
settings = get_settings()
cache = TTLCache(settings.cache_ttl)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.http = httpx.AsyncClient(
        timeout=settings.request_timeout,
        headers={"User-Agent": settings.full_user_agent},
        follow_redirects=True,
    )
    yield
    await app.state.http.aclose()


app = FastAPI(title="getbook", version="0.1.0", lifespan=lifespan)


@app.get("/api/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


async def query_sources(
    client: httpx.AsyncClient, q: str, isbn: str | None, lang: str | None, page: int, limit: int,
) -> tuple[list[list[Book]], list[str]]:
    """Interroge les sources en parallèle ; une source en panne n'empêche pas les autres."""
    names = ["Google Books", "BnF", "Sudoc", "Open Library"]
    results = await asyncio.gather(
        google.search(client, q, isbn, lang, page, limit, settings.google_books_api_key),
        bnf.search(client, q, isbn, lang, page, limit),
        sudoc.search(client, q, isbn, page, limit),
        openlibrary.search(client, q, isbn, lang, page, limit),
        return_exceptions=True,
    )
    lists, errors = [], []
    for name, res in zip(names, results):
        if isinstance(res, SourcePaused):
            errors.append(f"{name} temporairement indisponible")
        elif isinstance(res, BaseException):
            log.warning("%s en erreur : %r", name, res)
            errors.append(f"{name} indisponible")
        else:
            lists.append(res)
    return lists, errors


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
    lists, errors = await query_sources(request.app.state.http, q, isbn, lang, page, limit)
    if not lists:
        raise HTTPException(status_code=502, detail="Aucune source disponible")

    books = add_isbn_covers(merge(*lists))
    if not isbn:
        books = rerank(books, q)
    response = SearchResponse(query=q, books=books, errors=errors)
    if not errors:
        cache.set(key, response)
    return response


@app.get("/api/books/{book_id}", response_model=Book)
async def get_book(
    request: Request,
    book_id: Annotated[str, PathParam(max_length=80, description="ISBN, gb-…, ol-OL…W")],
    lang: Annotated[str | None, Query(max_length=5)] = "fr",
) -> Book:
    """Fiche complète d'un livre : toutes les sources interrogées par ISBN et fusionnées,
    synopsis Open Library en complément si aucun autre n'en fournit."""
    lang = lang or None
    key = ("book", book_id, lang)
    if cached := cache.get(key):
        return cached

    client: httpx.AsyncClient = request.app.state.http
    book: Book | None = None
    try:
        if book_id.startswith("gb-"):
            book = await google.get(client, book_id[3:], settings.google_books_api_key)
        elif book_id.startswith("ol-"):
            book = await openlibrary.get(client, book_id[3:], lang)
    except httpx.HTTPError as exc:
        log.warning("Lecture de %s en erreur : %r", book_id, exc)

    isbn = looks_like_isbn(book_id) or (book and (book.isbn_13 or book.isbn_10))
    errors: list[str] = []
    if isbn:
        lists, errors = await query_sources(client, isbn, isbn, lang, 1, 5)
        merged = merge([book] if book else [], *lists)
        book = merged[0] if merged else book
        add_isbn_covers([book] if book else [])
    if book is None:
        raise HTTPException(status_code=404, detail="Livre introuvable")

    if not book.description and book.openlibrary_work:
        try:
            book.description = await openlibrary.work_description(client, book.openlibrary_work)
        except httpx.HTTPError:
            errors.append("Open Library indisponible")
    if not book.description and settings.contact:
        try:
            if found := await wikipedia.summary(client, book, lang or "fr"):
                book.description, url = found
                book.sources.append("wikipedia")
                book.links["wikipedia"] = url
        except (httpx.HTTPError, SourcePaused) as exc:
            log.warning("Wikipédia en erreur : %r", exc)
    if not errors:
        cache.set(key, book)
    return book


@app.get("/api/openlibrary/works/{work}/description", response_model=DescriptionResponse)
async def work_description(
    request: Request, work: Annotated[str, PathParam(pattern=r"^OL\d+W$")],
) -> DescriptionResponse:
    try:
        desc = await openlibrary.work_description(request.app.state.http, work)
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail="Open Library indisponible") from exc
    return DescriptionResponse(work=work, description=desc)


class SPAStaticFiles(StaticFiles):
    """Fichiers du front ; toute autre adresse (ex. /livre/…) renvoie index.html."""

    async def get_response(self, path: str, scope):
        try:
            return await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            if exc.status_code != 404 or scope["path"].startswith("/api/"):
                raise
            return await super().get_response("index.html", scope)


# Front compilé (PWA) servi à la racine, après les routes /api
static = Path(settings.static_dir)
if static.is_dir():
    app.mount("/", SPAStaticFiles(directory=static, html=True), name="front")
