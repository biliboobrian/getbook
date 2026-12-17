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
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from .auth import COOKIE, SESSION_TTL, Accounts, AdminInvite, AuthError, Credentials, InviteCheck, InviteInfo, \
    NewInvite, Registration, User, UserInfo, UserUpdate
from .chapters import Chapters
from .config import get_settings
from .covers import CoverStore, localize
from .db import Database
from .downloads import BookRef, Downloader, DownloadJob, MediaCheck, Requester, Track, is_media_url, media_type
from .fuzzy import fold, rerank
from .items import Item, ItemKind, ItemStore
from .licenses import LicensePolicy, LicenseRule, LicensesAdmin, describe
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
    app.state.accounts = Accounts(app.state.db)
    setup_token = settings.admin_setup_token or secrets.token_urlsafe(24)
    if await app.state.accounts.setup(setup_token):
        log.warning("Aucun compte : créez le compte administrateur avec le lien /inscription/%s", setup_token)
    app.state.covers = CoverStore(app.state.db, data / "covers")

    async def catalog(q: str, lang: str | None) -> list[Book]:
        found = await find_books(app, q, lang, 1, 10)
        if found is None:
            raise RuntimeError("aucune source disponible")
        return found[0]
    app.state.items = ItemStore(app.state.db, catalog)
    app.state.downloads = Downloader(
        app.state.db, data / "downloads", max_bytes=settings.download_max_file_mb * 1024 * 1024,
        max_total=int(settings.downloads_max_gb * 1024 ** 3), keep=settings.downloads_keep_days * 24 * 3600,
        concurrent=settings.downloads_concurrent)
    await app.state.downloads.prune()
    await app.state.downloads.analyse_missing()
    await app.state.downloads.probe_missing()  # format des fichiers déjà présents (en tâche de fond)  # chapitres des livres déjà présents (en tâche de fond)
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

# ---------- comptes ----------
# Toute l'API demande une session, sauf la connexion / l'inscription et l'administration
# (qui a son propre contrôle : compte administrateur ou ADMIN_PASSWORD).
PUBLIC_API = ("/api/health", "/api/auth/", "/api/admin/")


@app.middleware("http")
async def require_session(request: Request, call_next):
    path = request.url.path
    request.state.user = None
    if path.startswith("/api/"):
        request.state.user = await request.app.state.accounts.user(request.cookies.get(COOKIE))
        if request.state.user is None and not path.startswith(PUBLIC_API):
            return JSONResponse({"detail": "Connexion requise"}, status_code=401)
    return await call_next(request)


def current_user(request: Request) -> User:
    if request.state.user is None:
        raise HTTPException(status_code=401, detail="Connexion requise")
    return request.state.user


def _signed_in(request: Request, user: User, token: str) -> JSONResponse:
    res = JSONResponse(user.model_dump())
    res.set_cookie(COOKIE, token, max_age=SESSION_TTL, httponly=True, samesite="lax",
                   secure=request.url.scheme == "https", path="/")
    return res


def _auth_error(exc: AuthError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=exc.detail)


@app.get("/api/auth/me", response_model=User)
async def me(request: Request) -> User:
    return current_user(request)


@app.post("/api/auth/login", response_model=User)
async def login(request: Request, creds: Credentials) -> JSONResponse:
    try:
        user, token = await request.app.state.accounts.login(creds, request.client.host if request.client else "")
    except AuthError as exc:
        raise _auth_error(exc) from exc
    return _signed_in(request, user, token)


@app.post("/api/auth/logout", status_code=204)
async def logout(request: Request) -> Response:
    await request.app.state.accounts.logout(request.cookies.get(COOKIE))
    res = Response(status_code=204)
    res.delete_cookie(COOKIE, path="/")
    return res


@app.get("/api/auth/invites/{token}", response_model=InviteCheck)
async def check_invite(request: Request, token: Annotated[str, PathParam(max_length=100)]) -> InviteCheck:
    """Lien d'inscription encore valable ? (page de création de compte)"""
    return await request.app.state.accounts.check_invite(token)


@app.post("/api/auth/register", response_model=User)
async def register(request: Request, reg: Registration) -> JSONResponse:
    """Création de compte avec un lien d'invitation (consommé), puis connexion."""
    try:
        user, token = await request.app.state.accounts.register(reg)
    except AuthError as exc:
        raise _auth_error(exc) from exc
    return _signed_in(request, user, token)


@app.post("/api/invites", response_model=NewInvite)
async def new_invite(request: Request) -> NewInvite:
    """Nouveau lien d'invitation, à usage unique, pour partager l'application."""
    return await request.app.state.accounts.invite(current_user(request))


@app.get("/api/invites", response_model=list[InviteInfo])
async def my_invites(request: Request) -> list[InviteInfo]:
    return await request.app.state.accounts.invites(current_user(request))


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


async def find_books(app: FastAPI, q: str, lang: str | None, page: int = 1, limit: int = 20,
                     ) -> tuple[list[Book], list[str]] | None:
    """Recherche catalogue servie depuis le cache serveur tant qu'il est valide ; sinon les
    sources sont interrogées et le résultat enregistré. Si toutes les sources tombent, la
    dernière version connue (None s'il n'y en a pas). Fiches non localisées."""
    db: Database = app.state.db
    q = q.strip()
    key = search_key(q, lang, page, limit)
    cached = await db.run(db.get_search, key)
    if cached and cached[2]:
        return cached[0], cached[1]

    isbn = looks_like_isbn(q)
    lists, errors = await query_sources(app.state.http, q, isbn, lang, page, limit)
    if not lists:
        if cached:  # cache périmé, mais mieux que rien
            return cached[0], errors + ["résultats en cache"]
        return None

    books = merge(*lists)
    if not isbn:
        books = rerank(books, q)
    books = await db.run(db.save_books, books)
    ttl = settings.search_ttl if not errors else settings.partial_search_ttl
    await db.run(db.save_search, key, books, errors, ttl)
    return books, errors


@app.get("/api/books", response_model=SearchResponse)
async def search_books(
    request: Request,
    q: Annotated[str, Query(min_length=1, max_length=300, description="Titre, auteur ou ISBN")],
    lang: Annotated[str | None, Query(max_length=5, description="Langue (ex. fr), vide = toutes")] = "fr",
    page: Annotated[int, Query(ge=1, le=20)] = 1,
    limit: Annotated[int, Query(ge=1, le=40)] = 20,
) -> SearchResponse:
    """Recherche de livres (cache serveur, voir find_books)."""
    found = await find_books(request.app, q, lang or None, page, limit)
    if found is None:
        raise HTTPException(status_code=502, detail="Aucune source disponible")
    books, errors = found
    return SearchResponse(query=q.strip(), books=await respond(request.app.state.db, books), errors=errors)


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
    return [LinkKind(key=p.key, label=p.label, icon=p.icon, item_kind=p.kind)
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


class BookItems(BaseModel):
    kind: str  # type de recherche (ebook, audiobook…)
    label: str
    item_kind: ItemKind
    queries: list[searxng.QueryRun]
    too_short: int = 0
    pending: int = 0  # items encore en cours d'identification
    items: list[Item]


async def localize_items(db: Database, items: list[Item]) -> list[Item]:
    books = [i.book for i in items if i.book]
    if not books:
        return items
    local = {b.id: b for b in await respond(db, books)}
    return [i.model_copy(update={"book": local.get(i.book.id, i.book)}) if i.book else i for i in items]


@app.get("/api/books/{book_id}/items/{kind}", response_model=BookItems)
async def book_items(
    request: Request,
    book_id: Annotated[str, PathParam(max_length=80)],
    kind: Annotated[str, PathParam(pattern=r"^[a-z0-9][a-z0-9-]{0,30}$")],
    lang: Annotated[str | None, Query(max_length=5)] = "fr",
) -> BookItems:
    """Résultats d'une recherche web (ebook, livre audio…) devenus des items enregistrés,
    chacun rattaché au livre qu'il contient : ce livre (same), un autre livre (other) ou
    inconnu. Les items à identifier sont « pending » : redemander jusqu'à pending = 0."""
    links = await book_links(request, book_id, kind, lang)
    db: Database = request.app.state.db
    profile = await db.run(db.get_profile, kind)
    page = await _book_for_links(request, book_id, lang or "fr")
    store: ItemStore = request.app.state.items
    items = await store.for_links(profile.kind, kind, links.results, page, lang or None)
    return BookItems(kind=kind, label=links.label, item_kind=profile.kind, queries=links.queries,
                     too_short=links.too_short, pending=sum(i.status == "pending" for i in items),
                     items=await localize_items(db, items))


class LibraryEntry(BaseModel):
    item: Item
    job: DownloadJob | None = None  # fichier audio préparé sur le serveur
    added_at: float


@app.get("/api/library", response_model=list[LibraryEntry])
async def library(request: Request) -> list[LibraryEntry]:
    """Bibliothèque : items audio (livres audio préparés, liens ajoutés) et texte (ebooks
    ajoutés). Un livre disponible en audio et en ebook y figure deux fois."""
    jobs = [j for j in await _downloader(request).all() if j.status == "done"]
    entries = await request.app.state.items.library(jobs)
    items = await localize_items(request.app.state.db, [e[0] for e in entries])
    user = current_user(request)
    return [LibraryEntry(item=item, job=job_view(job, user) if job else None, added_at=at)
            for item, (_, job, at) in zip(items, entries)]


@app.put("/api/items/{item_id}/library", response_model=Item)
async def add_to_library(request: Request, item_id: Annotated[str, PathParam(pattern=r"^[0-9a-f]{16}$")]) -> Item:
    """Ajoute l'item à la bibliothèque."""
    return await _save_item(request, item_id, True)


@app.delete("/api/items/{item_id}/library", response_model=Item)
async def remove_from_library(request: Request, item_id: Annotated[str, PathParam(pattern=r"^[0-9a-f]{16}$")]) -> Item:
    """Retire l'item de la bibliothèque (un fichier audio préparé reste sur le serveur)."""
    return await _save_item(request, item_id, False)


async def _save_item(request: Request, item_id: str, saved: bool) -> Item:
    item = await request.app.state.items.save(item_id, saved)
    if item is None:
        raise HTTPException(status_code=404, detail="Item inconnu")
    return (await localize_items(request.app.state.db, [item]))[0]


@app.get("/api/items/{item_id}", response_model=Item)
async def get_item(request: Request, item_id: Annotated[str, PathParam(pattern=r"^[0-9a-f]{16}$")]) -> Item:
    """Item (livre audio ou ebook trouvé sur le web) et le livre qu'il contient."""
    item = await request.app.state.items.get(item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Item inconnu")
    return (await localize_items(request.app.state.db, [item]))[0]


# ---------- administration ----------

async def require_admin(request: Request, authorization: Annotated[str | None, Header()] = None) -> None:
    """Compte administrateur connecté, ou mot de passe ADMIN_PASSWORD envoyé en
    « Authorization: Bearer … »."""
    if request.state.user is not None and request.state.user.is_admin:
        return
    token = (authorization or "").removeprefix("Bearer ").strip()
    if not settings.admin_password:
        if request.state.user is not None:
            raise HTTPException(status_code=403, detail="Réservé aux comptes administrateurs")
        raise HTTPException(status_code=401, detail="Connectez-vous avec un compte administrateur")
    if not secrets.compare_digest(token.encode(), settings.admin_password.encode()):
        await asyncio.sleep(1)  # freine les essais de mot de passe
        raise HTTPException(status_code=401, detail="Mot de passe incorrect")


admin = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin)])


class AdminInfo(BaseModel):
    fields: dict[str, str]
    searxng: bool
    user: User | None = None  # compte connecté (None : accès par ADMIN_PASSWORD)


class TestRequest(BaseModel):
    book_id: str = Field(min_length=1, max_length=300)  # ISBN, identifiant, ou titre / auteur
    lang: str = Field(default="fr", max_length=5)
    profile: LinkProfile


class TestResponse(BaseModel):
    book: Book
    links: searxng.WebLinks


@admin.get("/info", response_model=AdminInfo)
async def admin_info(request: Request) -> AdminInfo:
    return AdminInfo(fields=FIELDS, searxng=bool(settings.searxng_url), user=request.state.user)


# --- comptes ---
@admin.get("/users", response_model=list[UserInfo])
async def admin_users(request: Request) -> list[UserInfo]:
    return await request.app.state.accounts.users()


@admin.patch("/users/{uid}", response_model=list[UserInfo])
async def admin_update_user(request: Request, uid: int, change: UserUpdate) -> list[UserInfo]:
    """Droits d'administration, ou nouveau mot de passe (les sessions du compte sont fermées)."""
    try:
        return await request.app.state.accounts.update_user(uid, change, request.state.user)
    except AuthError as exc:
        raise _auth_error(exc) from exc


@admin.delete("/users/{uid}", status_code=204)
async def admin_delete_user(request: Request, uid: int) -> Response:
    try:
        await request.app.state.accounts.delete_user(uid, request.state.user)
    except AuthError as exc:
        raise _auth_error(exc) from exc
    return Response(status_code=204)


# --- livres audio du serveur ---
class StoredAudio(BaseModel):
    job: DownloadJob
    accessed_at: float  # dernière écoute ou demande
    disk_bytes: int  # place occupée (fichiers partiels compris)


class StoredAudios(BaseModel):
    items: list[StoredAudio]
    total_bytes: int
    max_bytes: int


@admin.get("/downloads", response_model=StoredAudios)
async def admin_downloads(request: Request) -> StoredAudios:
    downloader: Downloader = request.app.state.downloads
    items = [StoredAudio(job=j, accessed_at=a, disk_bytes=b) for j, a, b in await downloader.stored()]
    return StoredAudios(items=items, total_bytes=sum(i.disk_bytes for i in items), max_bytes=downloader.max_total)


@admin.delete("/downloads/{jid}", status_code=204)
async def admin_delete_download(request: Request, jid: Annotated[str, PathParam(pattern=r"^[0-9a-f]{20}$")]) -> Response:
    """Supprime un livre audio du serveur (pour tous les comptes)."""
    try:
        found = await request.app.state.downloads.delete(jid)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not found:
        raise HTTPException(status_code=404, detail="Livre audio inconnu")
    return Response(status_code=204)


class InviteRequest(BaseModel):
    admin: bool = False


@admin.get("/invites", response_model=list[AdminInvite])
async def admin_invites(request: Request) -> list[AdminInvite]:
    return await request.app.state.accounts.all_invites()


@admin.post("/invites", response_model=NewInvite)
async def admin_new_invite(request: Request, body: InviteRequest) -> NewInvite:
    return await request.app.state.accounts.invite(request.state.user, admin=body.admin)


@admin.delete("/invites/{invite_id}", status_code=204)
async def admin_revoke_invite(request: Request, invite_id: Annotated[str, PathParam(pattern=r"^[0-9a-f]{64}$")]) -> Response:
    if not await request.app.state.accounts.revoke_invite(invite_id):
        raise HTTPException(status_code=404, detail="Invitation inconnue ou déjà utilisée")
    return Response(status_code=204)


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
    book = None
    if len(body.book_id) <= 80:
        try:
            book = await _book_for_links(request, body.book_id.strip(), body.lang)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
    if book is None:  # pas un identifiant : titre / auteur, 1er livre trouvé
        found = await find_books(request.app, body.book_id, body.lang or None, 1, 5)
        if not found or not found[0]:
            raise HTTPException(status_code=404, detail=f"Aucun livre trouvé pour « {body.book_id} »")
        book = found[0][0]
    try:
        links = await searxng.run_profile(request.app.state.http, settings.searxng_url, book,
                                          body.profile, body.lang)
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail="SearXNG indisponible") from exc
    return TestResponse(book=localize(book), links=links)


class LicensesUpdate(BaseModel):
    rules: list[LicenseRule]
    require_license: bool = False


async def _licenses_admin(request: Request) -> LicensesAdmin:
    downloader: Downloader = request.app.state.downloads
    return LicensesAdmin(licenses=describe(downloader.policy), seen=await downloader.seen_licenses(),
                         require_license=downloader.policy.require_license)


@admin.get("/licenses", response_model=LicensesAdmin)
async def admin_licenses(request: Request) -> LicensesAdmin:
    """Licences déclarées par les sources, et licences rencontrées dans les liens."""
    return await _licenses_admin(request)


@admin.put("/licenses", response_model=LicensesAdmin)
async def admin_save_licenses(request: Request, body: LicensesUpdate) -> LicensesAdmin:
    """S'applique aussitôt, y compris aux liens déjà contrôlés (la licence brute est en cache)."""
    try:
        policy = LicensePolicy(rules=body.rules, require_license=body.require_license)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=exc.errors()[0]["msg"].removeprefix("Value error, ")) from exc
    await request.app.state.downloads.set_policy(policy)
    return await _licenses_admin(request)


app.include_router(admin)


# ---------- téléchargement des liens vidéo / audio (yt-dlp) ----------

def _downloader(request: Request) -> Downloader:
    if not settings.downloads_enabled:
        raise HTTPException(status_code=503, detail="Téléchargements désactivés")
    return request.app.state.downloads


class DownloadRequest(BaseModel):
    url: str = Field(min_length=8, max_length=2000)
    book: BookRef | None = None


@app.get("/api/media/check", response_model=MediaCheck)
async def media_check(request: Request, url: Annotated[str, Query(min_length=8, max_length=2000)]) -> MediaCheck:
    """Le lien peut-il être téléchargé ? (site pris en charge, licence déclarée pour l'affichage)"""
    return await _downloader(request).check(url)


def job_view(job: DownloadJob, user: User) -> DownloadJob:
    """Préparation vue par un compte : la sienne ou non, interruptible ou non. Les comptes
    qui l'attendent ne sont montrés qu'aux administrateurs (file d'attente)."""
    active = job.status in ("queued", "running")
    mine = active and any(r.id == user.id for r in job.requesters)
    return job.model_copy(update={
        "mine": mine, "can_cancel": active and (mine or user.is_admin),
        "requesters": list(job.requesters) if active and user.is_admin else []})


def requester(user: User) -> Requester:
    return Requester(id=user.id, login=user.login)


@app.get("/api/downloads", response_model=list[DownloadJob])
async def list_downloads(request: Request) -> list[DownloadJob]:
    """Tous les livres audio préparés sur le serveur (bibliothèque), et ceux en préparation."""
    user = current_user(request)
    return [job_view(j, user) for j in await _downloader(request).all()]


@app.post("/api/downloads", response_model=DownloadJob)
async def start_download(request: Request, body: DownloadRequest) -> DownloadJob:
    if not is_media_url(body.url):
        raise HTTPException(status_code=422, detail="Site non pris en charge")
    try:
        user = current_user(request)
        return job_view(await _downloader(request).start(body.url, body.book, requester(user)), user)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


class CancelResult(BaseModel):
    cancelled: bool  # False : demande retirée, la préparation continue pour d'autres comptes


@app.post("/api/downloads/{jid}/cancel", response_model=CancelResult)
async def cancel_download(request: Request, jid: Annotated[str, PathParam(pattern=r"^[0-9a-f]{20}$")]) -> CancelResult:
    """Interrompt une préparation (attente, téléchargement, conversion) : la sienne, ou
    n'importe laquelle pour un administrateur."""
    user = current_user(request)
    try:
        done = await _downloader(request).cancel(jid, requester(user), admin=user.is_admin)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="Aucune préparation en cours") from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return CancelResult(cancelled=done)


@app.put("/api/downloads/{jid}/book", response_model=DownloadJob)
async def download_book(request: Request, jid: Annotated[str, PathParam(pattern=r"^[0-9a-f]{20}$")],
                        book: BookRef) -> DownloadJob:
    """Livre d'origine d'un fichier préparé sans (ex. avant cette fonction) : jaquette et
    page du livre dans la bibliothèque."""
    job = await _downloader(request).attach_book(jid, book)
    if job is None:
        raise HTTPException(status_code=404, detail="Téléchargement inconnu")
    return job_view(job, current_user(request))


@app.get("/api/downloads/{jid}", response_model=DownloadJob)
async def download_status(request: Request, jid: Annotated[str, PathParam(pattern=r"^[0-9a-f]{20}$")]) -> DownloadJob:
    job = await _downloader(request).get(jid)
    if job is None:
        raise HTTPException(status_code=404, detail="Téléchargement inconnu")
    return job_view(job, current_user(request))


@app.get("/api/downloads/{jid}/file")
async def download_file(request: Request, jid: Annotated[str, PathParam(pattern=r"^[0-9a-f]{20}$")]) -> FileResponse:
    downloader = _downloader(request)
    job = await downloader.get(jid)
    path = downloader.file(job) if job else None
    if path is None:
        raise HTTPException(status_code=404, detail="Fichier indisponible")
    await downloader.touch(jid)
    return FileResponse(path, filename=path.name, media_type=media_type(path), headers={"Cache-Control": "private, max-age=3600"})


async def _ready_file(request: Request, jid: str) -> tuple[Downloader, Path]:
    downloader = _downloader(request)
    job = await downloader.get(jid)
    path = downloader.file(job) if job else None
    if path is None:
        raise HTTPException(status_code=404, detail="Fichier indisponible")
    return downloader, path


@app.get("/api/downloads/{jid}/tracks", response_model=list[Track])
async def download_tracks(request: Request, jid: Annotated[str, PathParam(pattern=r"^[0-9a-f]{20}$")]) -> list[Track]:
    """Pistes écoutables dans l'app (un livre en chapitres : une piste par chapitre)."""
    downloader, path = await _ready_file(request, jid)
    tracks = await asyncio.to_thread(downloader.tracks, path)
    return [Track(index=i, name=name, size=size) for i, (name, _, size) in enumerate(tracks)]


@app.get("/api/downloads/{jid}/chapters", response_model=Chapters)
async def download_chapters(request: Request, jid: Annotated[str, PathParam(pattern=r"^[0-9a-f]{20}$")]) -> Chapters:
    """Chapitres d'un livre en un seul fichier : inscrits dans le fichier, sinon repérés
    par les longs silences. Recherchés à la première demande (« pending » en attendant)."""
    found = await _downloader(request).chapters(jid)
    if found is None:
        raise HTTPException(status_code=404, detail="Fichier indisponible")
    return found


@app.get("/api/downloads/{jid}/tracks/{n}")
async def download_track(request: Request, jid: Annotated[str, PathParam(pattern=r"^[0-9a-f]{20}$")],
                         n: Annotated[int, PathParam(ge=0, le=1000)]) -> Response:
    """Lecture d'une piste dans le lecteur de l'app, avec avance rapide (en-tête Range)."""
    downloader, path = await _ready_file(request, jid)
    tracks = await asyncio.to_thread(downloader.tracks, path)
    if n >= len(tracks):
        raise HTTPException(status_code=404, detail="Piste inconnue")
    name, offset, size = tracks[n]
    await downloader.touch(jid)
    mtype = media_type(Path(name)) or "application/octet-stream"
    headers = {"Cache-Control": "private, max-age=3600", "Accept-Ranges": "bytes"}
    if path.suffix.lower() != ".zip":
        return FileResponse(path, media_type=mtype, headers=headers)
    start, end = 0, size - 1
    status = 200
    if rng := _byte_range(request.headers.get("range"), size):
        start, end = rng
        status = 206
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    elif request.headers.get("range"):
        return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
    headers["Content-Length"] = str(end - start + 1)
    return StreamingResponse(_read_part(path, offset + start, end - start + 1), status_code=status,
                             media_type=mtype, headers=headers)


def _byte_range(header: str | None, size: int) -> tuple[int, int] | None:
    """« bytes=100-199 », « bytes=100- », « bytes=-500 » → (début, fin) inclus ; None si invalide."""
    if not header or not header.startswith("bytes=") or "," in header or size == 0:
        return None
    first, _, last = header[6:].strip().partition("-")
    try:
        if first:
            start, end = int(first), int(last) if last else size - 1
        else:
            start, end = size - int(last), size - 1
    except ValueError:
        return None
    start, end = max(start, 0), min(end, size - 1)
    return (start, end) if start <= end else None


async def _read_part(path: Path, offset: int, length: int):
    with path.open("rb") as f:
        await asyncio.to_thread(f.seek, offset)
        while length > 0:
            chunk = await asyncio.to_thread(f.read, min(length, 256 * 1024))
            if not chunk:
                break
            length -= len(chunk)
            yield chunk


@app.get("/api/covers/{name}")
async def cover(
    request: Request, name: Annotated[str, PathParam(pattern=r"^[0-9a-f]{24}-[ls]\.webp$")],
) -> Response:
    """Jaquette compressée (WebP), récupérée et mise en cache à la première demande."""
    h, size = name[:24], name[25]
    path = await request.app.state.covers.get(request.app.state.http, h, size)
    if path is None:
        # pas gardé par le navigateur : la jaquette peut être trouvée au prochain essai
        return Response(status_code=404, headers={"Cache-Control": "no-store"})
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
