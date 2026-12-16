"""Cache persistant SQLite : fiches de livres, résultats de recherche, état des jaquettes.

Optimisations : mode WAL (lectures concurrentes), synchronous=NORMAL, mémoire mappée,
index partiels sur les ISBN, tables sans rowid pour les clés texte, requêtes groupées
en transactions. Les accès passent par un thread (asyncio.to_thread) pour ne pas
bloquer le serveur."""
import asyncio
import hashlib
import json
import re
import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import urlencode

from .fuzzy import main_title, words
from .merge import fill
from .models import Book
from .profiles import DEFAULT_PROFILES, LinkProfile

T = TypeVar("T")

SCHEMA = """
CREATE TABLE IF NOT EXISTS books (
    id         TEXT PRIMARY KEY,
    isbn13     TEXT,
    isbn10     TEXT,
    data       TEXT NOT NULL,          -- fiche complète (JSON), URLs d'origine des jaquettes
    updated_at REAL NOT NULL,
    detail_at  REAL                    -- dernière fiche complète (page livre)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS books_isbn13 ON books(isbn13) WHERE isbn13 IS NOT NULL;
CREATE INDEX IF NOT EXISTS books_isbn10 ON books(isbn10) WHERE isbn10 IS NOT NULL;

CREATE TABLE IF NOT EXISTS searches (
    key        TEXT PRIMARY KEY,       -- requête normalisée + langue + page + limite
    book_ids   TEXT NOT NULL,          -- ids ordonnés (JSON)
    errors     TEXT NOT NULL,
    expires_at REAL NOT NULL,
    created_at REAL NOT NULL
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS searches_expires ON searches(expires_at);

CREATE TABLE IF NOT EXISTS web_links (
    key        TEXT PRIMARY KEY,       -- livre + type (ebook / audiobook) + langue
    data       TEXT NOT NULL,          -- résultats SearXNG (JSON)
    expires_at REAL NOT NULL
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS link_profiles (
    key        TEXT PRIMARY KEY,       -- type de recherche web (ebook, audiobook…)
    data       TEXT NOT NULL,          -- réglages (JSON)
    updated_at REAL NOT NULL
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS app_settings (
    key        TEXT PRIMARY KEY,       -- réglage de l'administration (licences…)
    data       TEXT NOT NULL,          -- JSON
    updated_at REAL NOT NULL
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS covers (
    hash       TEXT PRIMARY KEY,       -- empreinte des URLs d'origine
    urls       TEXT NOT NULL,          -- URLs candidates (JSON), par ordre de préférence
    status     TEXT NOT NULL DEFAULT 'pending',  -- pending | ok | missing
    bytes      INTEGER,
    retry_at   REAL,
    updated_at REAL NOT NULL
) WITHOUT ROWID;
"""


# zoom=1 : seul niveau fiable (les zooms supérieurs renvoient surtout une image générique)
GOOGLE_COVER = "https://books.google.com/books/content?vid=ISBN{isbn}&printsec=frontcover&img=1&zoom=1"
OL_COVER = "https://covers.openlibrary.org/b/isbn/{isbn}-L.jpg?default=false"
# Dernier recours : même œuvre retrouvée sur Open Library par titre + nom de l'auteur
OL_TITLE_SEARCH = "https://openlibrary.org/search.json?"


def title_search_url(book: Book) -> str | None:
    """Recherche Open Library par titre principal et nom de l'auteur ; aucune sans auteur
    (un titre seul, ex. « Victor Hugo », désignerait trop de livres différents)."""
    surname = None
    if book.authors:
        # nom de famille : « Poe, Edgar Allan » (catalogues) ou « Edgar Allan Poe »
        author = book.authors[0]
        names = words(author.split(",")[0]) if "," in author else words(author)[-1:]
        surname = max(names, key=len, default=None)
    # titres de catalogue : guillemets et lettres restituées entre crochets (« trembleme[n]t »)
    title = re.sub(r"\[([^\]]*)\]", r"\1", main_title(book.title))
    title = re.sub(r"[\"«»“”]", "", title).strip()
    if not surname or len(surname) < 2 or len(title) < 2:
        return None
    return OL_TITLE_SEARCH + urlencode({"title": title, "author": surname, "limit": 5,
                                        "fields": "title,author_name,cover_i"})


def cover_urls(book: Book) -> list[str]:
    """Jaquettes candidates, par ordre de préférence (la 1re qui fournit une vraie image
    l'emporte) : grande image de la source, Open Library par ISBN (grande), vignette de
    la source, Google Books par ISBN (128 px, mais couvre beaucoup de livres), puis la
    même œuvre cherchée sur Open Library par titre et auteur (livres sans ISBN…)."""
    isbn = book.isbn_13 or book.isbn_10
    if isbn and isbn.startswith("9790"):  # ISMN (partitions) : pas un livre
        isbn = None
    urls = [
        book.cover_url,
        OL_COVER.format(isbn=isbn) if isbn else None,
        book.thumbnail_url,
        GOOGLE_COVER.format(isbn=isbn) if isbn else None,
        title_search_url(book),
    ]
    return list(dict.fromkeys(u for u in urls if u and u.startswith("http")))


LONG_MISSING = 3600  # jaquette introuvable pour plus d'une heure : plus proposée


def cover_hash(urls: list[str]) -> str:
    return hashlib.sha1("|".join(urls).encode()).hexdigest()[:24]


class Database:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        for pragma in (
            "journal_mode=WAL", "synchronous=NORMAL", "temp_store=MEMORY",
            "mmap_size=268435456", "cache_size=-32000", "busy_timeout=5000",
        ):
            self.conn.execute(f"PRAGMA {pragma}")
        self.conn.executescript(SCHEMA)
        self.seed_profiles()

    # --- exécution hors de la boucle asyncio, sérialisée ---
    async def run(self, fn: Callable[..., T], *args: Any) -> T:
        return await asyncio.to_thread(self._locked, fn, *args)

    def _locked(self, fn: Callable[..., T], *args: Any) -> T:
        with self.lock:
            return fn(*args)

    def _tx(self, fn: Callable[[], T]) -> T:
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            result = fn()
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        self.conn.execute("COMMIT")
        return result

    # --- livres ---
    def _find(self, book: Book) -> sqlite3.Row | None:
        row = self.conn.execute("SELECT * FROM books WHERE id = ?", (book.id,)).fetchone()
        if not row and book.isbn_13:
            row = self.conn.execute("SELECT * FROM books WHERE isbn13 = ?", (book.isbn_13,)).fetchone()
        if not row and book.isbn_10:
            row = self.conn.execute("SELECT * FROM books WHERE isbn10 = ?", (book.isbn_10,)).fetchone()
        return row

    def _upsert(self, book: Book, detail: bool) -> Book:
        now = time.time()
        row = self._find(book)
        if row:
            # la nouvelle fiche prime ; l'ancienne comble ses trous (aucune donnée perdue)
            merged = book.model_copy(deep=True)
            fill(merged, Book.model_validate_json(row["data"]))
            merged.id = row["id"]
            self.conn.execute(
                "UPDATE books SET isbn13 = ?, isbn10 = ?, data = ?, updated_at = ?,"
                " detail_at = COALESCE(?, detail_at) WHERE id = ?",
                (merged.isbn_13, merged.isbn_10, merged.model_dump_json(), now,
                 now if detail else None, merged.id),
            )
        else:
            merged = book
            self.conn.execute(
                "INSERT INTO books (id, isbn13, isbn10, data, updated_at, detail_at) VALUES (?, ?, ?, ?, ?, ?)",
                (book.id, book.isbn_13, book.isbn_10, book.model_dump_json(), now, now if detail else None),
            )
        self._register_cover(merged, now)
        return merged

    def _register_cover(self, book: Book, now: float) -> None:
        if urls := cover_urls(book):
            self.conn.execute(
                "INSERT OR IGNORE INTO covers (hash, urls, updated_at) VALUES (?, ?, ?)",
                (cover_hash(urls), json.dumps(urls), now),
            )

    def register_covers(self, books: list[Book]) -> set[str]:
        """Garantit que chaque jaquette annoncée est connue (ex. fiches servies depuis
        le cache après un changement des fournisseurs de jaquettes). Renvoie les jaquettes
        connues comme introuvables pour longtemps ; après un échec temporaire (source en
        pause, nouvel essai sous peu), l'adresse reste proposée pour que l'app réessaie."""
        now = time.time()
        self._tx(lambda: [self._register_cover(b, now) for b in books])
        hashes = list({cover_hash(urls) for b in books if (urls := cover_urls(b))})
        missing: set[str] = set()
        for i in range(0, len(hashes), 500):
            chunk = hashes[i:i + 500]
            missing.update(r[0] for r in self.conn.execute(
                f"SELECT hash FROM covers WHERE status = 'missing' AND retry_at > ? "
                f"AND hash IN ({','.join('?' * len(chunk))})", (now + LONG_MISSING, *chunk)))
        return missing

    def save_books(self, books: list[Book], detail: bool = False) -> list[Book]:
        """Enregistre/enrichit les fiches ; renvoie les fiches fusionnées, sans doublons."""
        def work() -> list[Book]:
            out, seen = [], set()
            for b in books:
                m = self._upsert(b, detail)
                if m.id not in seen:
                    seen.add(m.id)
                    out.append(m)
            return out
        return self._tx(work)

    def get_book(self, key: str) -> tuple[Book, float | None] | None:
        """Par id de fiche ou par ISBN."""
        row = (self.conn.execute("SELECT * FROM books WHERE id = ?", (key,)).fetchone()
               or self.conn.execute("SELECT * FROM books WHERE isbn13 = ?", (key,)).fetchone()
               or self.conn.execute("SELECT * FROM books WHERE isbn10 = ?", (key,)).fetchone())
        return (Book.model_validate_json(row["data"]), row["detail_at"]) if row else None

    def _books_by_ids(self, ids: list[str]) -> list[Book]:
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        rows = self.conn.execute(f"SELECT id, data FROM books WHERE id IN ({marks})", ids).fetchall()
        by_id = {r["id"]: Book.model_validate_json(r["data"]) for r in rows}
        return [by_id[i] for i in ids if i in by_id]

    # --- recherches ---
    def get_search(self, key: str) -> tuple[list[Book], list[str], bool] | None:
        """(livres, erreurs, encore valide ?) ou None si jamais vue."""
        row = self.conn.execute("SELECT * FROM searches WHERE key = ?", (key,)).fetchone()
        if not row:
            return None
        books = self._books_by_ids(json.loads(row["book_ids"]))
        return books, json.loads(row["errors"]), row["expires_at"] > time.time()

    def save_search(self, key: str, books: list[Book], errors: list[str], ttl: float) -> None:
        now = time.time()
        self.conn.execute(
            "INSERT OR REPLACE INTO searches (key, book_ids, errors, expires_at, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (key, json.dumps([b.id for b in books]), json.dumps(errors), now + ttl, now),
        )

    # --- liens web (ebook / livre audio) ---
    def get_links(self, key: str) -> tuple[str, bool] | None:
        """(JSON, encore valide ?) ou None."""
        row = self.conn.execute("SELECT data, expires_at FROM web_links WHERE key = ?", (key,)).fetchone()
        return (row["data"], row["expires_at"] > time.time()) if row else None

    def save_links(self, key: str, data: str, ttl: float) -> None:
        self.conn.execute("INSERT OR REPLACE INTO web_links (key, data, expires_at) VALUES (?, ?, ?)",
                          (key, data, time.time() + ttl))

    # --- types de recherche web (administration) ---
    def seed_profiles(self) -> None:
        """Ebook et Audiobook par défaut, au premier démarrage uniquement."""
        if self.conn.execute("SELECT COUNT(*) FROM link_profiles").fetchone()[0] == 0:
            for p in DEFAULT_PROFILES:
                self.save_profile(p)

    def list_profiles(self) -> list[LinkProfile]:
        rows = self.conn.execute("SELECT data FROM link_profiles").fetchall()
        profiles = [LinkProfile.model_validate_json(r["data"]) for r in rows]
        return sorted(profiles, key=lambda p: (p.order, p.label.lower()))

    def get_profile(self, key: str) -> LinkProfile | None:
        row = self.conn.execute("SELECT data FROM link_profiles WHERE key = ?", (key,)).fetchone()
        return LinkProfile.model_validate_json(row["data"]) if row else None

    def save_profile(self, profile: LinkProfile) -> None:
        self.conn.execute("INSERT OR REPLACE INTO link_profiles (key, data, updated_at) VALUES (?, ?, ?)",
                          (profile.key, profile.model_dump_json(), time.time()))

    def delete_profile(self, key: str) -> bool:
        return self.conn.execute("DELETE FROM link_profiles WHERE key = ?", (key,)).rowcount > 0

    # --- réglages de l'administration ---
    def get_setting(self, key: str) -> str | None:
        row = self.conn.execute("SELECT data FROM app_settings WHERE key = ?", (key,)).fetchone()
        return row["data"] if row else None

    def save_setting(self, key: str, data: str) -> None:
        self.conn.execute("INSERT OR REPLACE INTO app_settings (key, data, updated_at) VALUES (?, ?, ?)",
                          (key, data, time.time()))

    # --- jaquettes ---
    def get_cover(self, h: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM covers WHERE hash = ?", (h,)).fetchone()

    def set_cover(self, h: str, status: str, size: int | None = None, retry_at: float | None = None) -> None:
        self.conn.execute(
            "UPDATE covers SET status = ?, bytes = ?, retry_at = ?, updated_at = ? WHERE hash = ?",
            (status, size, retry_at, time.time(), h),
        )

    # --- maintenance ---
    def cleanup(self, keep_stale: float) -> None:
        """Supprime les recherches expirées depuis longtemps, optimise les index."""
        self.conn.execute("DELETE FROM searches WHERE expires_at < ?", (time.time() - keep_stale,))
        self.conn.execute("DELETE FROM web_links WHERE expires_at < ?", (time.time() - keep_stale,))
        self.conn.execute("PRAGMA optimize")

    def stats(self) -> dict[str, int]:
        q = lambda sql: self.conn.execute(sql).fetchone()[0]  # noqa: E731
        return {
            "books": q("SELECT COUNT(*) FROM books"),
            "searches": q("SELECT COUNT(*) FROM searches"),
            "web_links": q("SELECT COUNT(*) FROM web_links"),
            "covers_cached": q("SELECT COUNT(*) FROM covers WHERE status = 'ok'"),
            "covers_missing": q("SELECT COUNT(*) FROM covers WHERE status = 'missing'"),
            "covers_bytes": q("SELECT COALESCE(SUM(bytes), 0) FROM covers WHERE status = 'ok'"),
            "db_bytes": self.path.stat().st_size if self.path.exists() else 0,
        }

    def clear(self) -> None:
        """Vide le cache (tests)."""
        self.conn.executescript("DELETE FROM books; DELETE FROM searches; DELETE FROM covers;"
                                " DELETE FROM web_links; DELETE FROM link_profiles; DELETE FROM app_settings;")
        self.seed_profiles()

    def close(self) -> None:
        self.conn.close()
