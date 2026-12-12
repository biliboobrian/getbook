import asyncio
import logging
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi import Path as PathParam
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from .config import get_settings
from .covers import CoverStore, localize
from .db import Database
from .downloads import Downloader, DownloadJob, MediaCheck, is_media_url, media_type
from .fuzzy import fold, rerank
from .merge import merge
from .models import Book, DescriptionResponse, SearchResponse
from .profiles import FIELDS, LinkKind, LinkProfile
from .sources import bnf, google, openlibrary, searxng, sudoc, swisscovery, wikipedia
from .utils import SourcePaused, looks_like_isbn

log = logging.getLogger("getbook")
settings = get_settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    data = Path(settings.data_dir)
    app.state.db = Database(data / "getbook.db")
    app.state.covers = CoverStore(app.state.db, data / "covers")
    app.state.downloads = Downloader(
        app.state.db, data / "downloads", max_bytes=settings.download_max_file_mb * 1024 * 1024,
        max_total=int(settings.downloads_max_gb * 1024 ** 3), keep=settings.downloads_keep_days * 24 * 3600)
    await app.state.downloads.prune()
    await app.state.db.run(app.state.db.cleanup, settings.stale_keep)
    app.state.http = httpx.AsyncClient(
        timeout=settings.request_timeout,
        headers={"User-Agent": settings.full_user_agent},
        follow_redirects=True,
    )
    yield
    await app.state.http.aclose()
    app.state.db.close()


app = FastAPI(title="getbook", version="0.1.0", lifespan=lifespan)


@app.get("/api/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/stats")
async def stats(request: Request) -> dict[str, int]:
    """Contenu du cache serveur."""
    db: Database = request.app.state.db
    return await db.run(db.stats)


async def query_sources(
    client: httpx.AsyncClient, q: str, isbn: str | None, lang: str | None, page: int, limit: int,
) -> tuple[list[list[Book]], list[str]]:
    """Interroge les sources en parallèle ; une source en panne n'empêche pas les autres."""
    names = ["Google Books", "BnF", "Sudoc", "swisscovery", "Open Library"]
    results = await asyncio.gather(
        google.search(client, q, isbn, lang, page, limit, settings.google_books_api_key),
        bnf.search(client, q, isbn, lang, page, limit),
        sudoc.search(client, q, isbn, page, limit),
        swisscovery.search(client, q, isbn, page, limit),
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


async def respond(db: Database, books: list[Book]) -> list[Book]:
    """Fiches prêtes à renvoyer : jaquettes enregistrées puis pointant vers le cache local."""
    missing = await db.run(db.register_covers, books)
    return [localize(b, missing) for b in books]


def search_key(q: str, lang: str | None, page: int, limit: int) -> str:
    return f"{' '.join(fold(q).split())}|{lang or ''}|{page}|{limit}"


@app.get("/api/books", response_model=SearchResponse)
async def search_books(
    request: Request,
    q: Annotated[str, Query(min_length=1, max_length=300, description="Titre, auteur ou ISBN")],
    lang: Annotated[str | None, Query(max_length=5, description="Langue (ex. fr), vide = toutes")] = "fr",
    page: Annotated[int, Query(ge=1, le=20)] = 1,
    limit: Annotated[int, Query(ge=1, le=40)] = 20,
) -> SearchResponse:
    """Recherche servie depuis le cache serveur tant qu'il est valide ; sinon les sources
    sont interrogées et le résultat enregistré. Si toutes les sources tombent, la dernière
    version connue est renvoyée."""
    db: Database = request.app.state.db
    q = q.strip()
    lang = lang or None
    key = search_key(q, lang, page, limit)
    cached = await db.run(db.get_search, key)
    if cached and cached[2]:
        books, errors, _ = cached
        return SearchResponse(query=q, books=await respond(db, books), errors=errors)

    isbn = looks_like_isbn(q)
    lists, errors = await query_sources(request.app.state.http, q, isbn, lang, page, limit)
    if not lists:
        if cached:  # cache périmé, mais mieux que rien
            return SearchResponse(query=q, books=await respond(db, cached[0]),
                                  errors=errors + ["résultats en cache"])
        raise HTTPException(status_code=502, detail="Aucune source disponible")

    books = merge(*lists)
    if not isbn:
        books = rerank(books, q)
    books = await db.run(db.save_books, books)
    ttl = settings.search_ttl if not errors else settings.partial_search_ttl
    await db.run(db.save_search, key, books, errors, ttl)
    return SearchResponse(query=q, books=await respond(db, books), errors=errors)


@app.get("/api/books/{book_id}", response_model=Book)
async def get_book(
    request: Request,
    book_id: Annotated[str, PathParam(max_length=80, description="ISBN, gb-…, ol-OL…W, bnf-…, sudoc-…")],
    lang: Annotated[str | None, Query(max_length=5)] = "fr",
) -> Book:
    """Fiche complète d'un livre : toutes les sources interrogées par ISBN et fusionnées,
    synopsis Open Library / Wikipédia en complément. Servie depuis le cache serveur tant
    qu'elle est récente ; la version en cache est renvoyée si les sources tombent."""
    db: Database = request.app.state.db
    lang = lang or None
    stored = await db.run(db.get_book, book_id)
    if stored and stored[1] and time.time() - stored[1] < settings.book_ttl:
        return (await respond(db, [stored[0]]))[0]

    client: httpx.AsyncClient = request.app.state.http
    book: Book | None = stored[0] if stored else None
    if book is None:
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
        # données fraîches des sources d'abord ; la fiche connue comble les manques
        merged = merge(*lists, [book] if book else [])
        book = merged[0] if merged else book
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

    # fiche marquée « complète » seulement si toutes les sources ont répondu
    saved = await db.run(db.save_books, [book], not errors)
    return (await respond(db, saved))[0]


@app.get("/api/link-kinds", response_model=list[LinkKind])
async def link_kinds(request: Request) -> list[LinkKind]:
    """Boutons de recherche web à afficher sur la page livre (types actifs, dans l'ordre)."""
    if not settings.searxng_url:
        return []
    db: Database = request.app.state.db
    return [LinkKind(key=p.key, label=p.label, icon=p.icon)
            for p in await db.run(db.list_profiles) if p.enabled]


async def _book_for_links(request: Request, book_id: str, lang: str) -> Book:
    db: Database = request.app.state.db
    stored = await db.run(db.get_book, book_id)
    return stored[0] if stored else await get_book(request, book_id, lang)


@app.get("/api/books/{book_id}/links/{kind}", response_model=searxng.WebLinks)
async def book_links(
    request: Request,
    book_id: Annotated[str, PathParam(max_length=80)],
    kind: Annotated[str, PathParam(pattern=r"^[a-z0-9][a-z0-9-]{0,30}$")],
    lang: Annotated[str | None, Query(max_length=5)] = "fr",
) -> searxng.WebLinks:
    """Liens web (ebook, livre audio…) selon le type de recherche configuré, via SearXNG.
    En cache ; le cache est invalidé dès que le type est modifié dans l'administration."""
    if not settings.searxng_url:
        raise HTTPException(status_code=503, detail="SearXNG n'est pas configuré (SEARXNG_URL)")
    db: Database = request.app.state.db
    profile = await db.run(db.get_profile, kind)
    if not profile or not profile.enabled:
        raise HTTPException(status_code=404, detail="Type de recherche inconnu")
    lang = lang or "fr"
    book = await _book_for_links(request, book_id, lang)
    key = f"{book.id}|{kind}|{lang}|{profile.version}"
    cached = await db.run(db.get_links, key)
    if cached and cached[1]:
        return searxng.WebLinks.model_validate_json(cached[0])
    try:
        links = await searxng.run_profile(request.app.state.http, settings.searxng_url, book, profile, lang)
    except httpx.HTTPError as exc:
        log.warning("SearXNG en erreur : %r", exc)
        raise HTTPException(status_code=502, detail="SearXNG indisponible") from exc
    if links.results:
        await db.run(db.save_links, key, links.model_dump_json(), settings.web_links_ttl)
    return links


# ---------- administration ----------

async def require_admin(authorization: Annotated[str | None, Header()] = None) -> None:
    """Mot de passe ADMIN_PASSWORD, envoyé en « Authorization: Bearer … »."""
    if not settings.admin_password:
        raise HTTPException(status_code=503, detail="Administration désactivée (définir ADMIN_PASSWORD)")
    token = (authorization or "").removeprefix("Bearer ").strip()
    if not secrets.compare_digest(token.encode(), settings.admin_password.encode()):
        await asyncio.sleep(1)  # freine les essais de mot de passe
        raise HTTPException(status_code=401, detail="Mot de passe incorrect")


admin = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin)])


class AdminInfo(BaseModel):
    fields: dict[str, str]
    searxng: bool


class TestRequest(BaseModel):
    book_id: str = Field(min_length=1, max_length=80)
    lang: str = Field(default="fr", max_length=5)
    profile: LinkProfile


class TestResponse(BaseModel):
    book: Book
    links: searxng.WebLinks


@admin.get("/info", response_model=AdminInfo)
async def admin_info() -> AdminInfo:
    return AdminInfo(fields=FIELDS, searxng=bool(settings.searxng_url))


@admin.get("/profiles", response_model=list[LinkProfile])
async def admin_profiles(request: Request) -> list[LinkProfile]:
    db: Database = request.app.state.db
    return await db.run(db.list_profiles)


@admin.put("/profiles/{key}", response_model=LinkProfile)
async def admin_save_profile(request: Request, key: str, profile: LinkProfile) -> LinkProfile:
    if profile.key != key:
        raise HTTPException(status_code=422, detail="La clé ne correspond pas à l'adresse")
    db: Database = request.app.state.db
    await db.run(db.save_profile, profile)
    return profile


@admin.delete("/profiles/{key}", status_code=204)
async def admin_delete_profile(request: Request, key: str) -> Response:
    db: Database = request.app.state.db
    if not await db.run(db.delete_profile, key):
        raise HTTPException(status_code=404, detail="Type de recherche inconnu")
    return Response(status_code=204)


@admin.post("/test", response_model=TestResponse)
async def admin_test(request: Request, body: TestRequest) -> TestResponse:
    """Essaie un type de recherche (même non enregistré) sur un livre, sans cache."""
    if not settings.searxng_url:
        raise HTTPException(status_code=503, detail="SearXNG n'est pas configuré (SEARXNG_URL)")
    book = await _book_for_links(request, body.book_id, body.lang)
    try:
        links = await searxng.run_profile(request.app.state.http, settings.searxng_url, book,
                                          body.profile, body.lang)
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail="SearXNG indisponible") from exc
    return TestResponse(book=localize(book), links=links)


app.include_router(admin)


# ---------- téléchargement des liens sous licence libre (yt-dlp) ----------

def _downloader(request: Request) -> Downloader:
    if not settings.downloads_enabled:
        raise HTTPException(status_code=503, detail="Téléchargements désactivés")
    return request.app.state.downloads


class DownloadRequest(BaseModel):
    url: str = Field(min_length=8, max_length=2000)


@app.get("/api/media/check", response_model=MediaCheck)
async def media_check(request: Request, url: Annotated[str, Query(min_length=8, max_length=2000)]) -> MediaCheck:
    """Le lien peut-il être téléchargé ? (licence Creative Commons ou domaine public)"""
    return await _downloader(request).check(url)


@app.post("/api/downloads", response_model=DownloadJob)
async def start_download(request: Request, body: DownloadRequest) -> DownloadJob:
    if not is_media_url(body.url):
        raise HTTPException(status_code=422, detail="Site non pris en charge")
    try:
        return await _downloader(request).start(body.url)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@app.get("/api/downloads/{jid}", response_model=DownloadJob)
async def download_status(request: Request, jid: Annotated[str, PathParam(pattern=r"^[0-9a-f]{20}$")]) -> DownloadJob:
    job = await _downloader(request).get(jid)
    if job is None:
        raise HTTPException(status_code=404, detail="Téléchargement inconnu")
    return job


@app.get("/api/downloads/{jid}/file")
async def download_file(request: Request, jid: Annotated[str, PathParam(pattern=r"^[0-9a-f]{20}$")]) -> FileResponse:
    downloader = _downloader(request)
    job = await downloader.get(jid)
    path = downloader.file(job) if job else None
    if path is None:
        raise HTTPException(status_code=404, detail="Fichier indisponible")
    await downloader.touch(jid)
    return FileResponse(path, filename=path.name, media_type=media_type(path), headers={"Cache-Control": "private, max-age=3600"})


@app.get("/api/covers/{name}")
async def cover(
    request: Request, name: Annotated[str, PathParam(pattern=r"^[0-9a-f]{24}-[ls]\.webp$")],
) -> Response:
    """Jaquette compressée (WebP), récupérée et mise en cache à la première demande."""
    h, size = name[:24], name[25]
    path = await request.app.state.covers.get(request.app.state.http, h, size)
    if path is None:
        return Response(status_code=404, headers={"Cache-Control": "public, max-age=3600"})
    return FileResponse(path, media_type="image/webp",
                        headers={"Cache-Control": "public, max-age=31536000, immutable"})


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
