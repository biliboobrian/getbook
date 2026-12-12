"""Cache persistant SQLite : fiches de livres, résultats de recherche, état des jaquettes.

Optimisations : mode WAL (lectures concurrentes), synchronous=NORMAL, mémoire mappée,
index partiels sur les ISBN, tables sans rowid pour les clés texte, requêtes groupées
en transactions. Les accès passent par un thread (asyncio.to_thread) pour ne pas
bloquer le serveur."""
import asyncio
import hashlib
import json
import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from .merge import fill
from .models import Book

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

CREATE TABLE IF NOT EXISTS covers (
    hash       TEXT PRIMARY KEY,       -- empreinte des URLs d'origine
    urls       TEXT NOT NULL,          -- URLs candidates (JSON), par ordre de préférence
    status     TEXT NOT NULL DEFAULT 'pending',  -- pending | ok | missing
    bytes      INTEGER,
    retry_at   REAL,
    updated_at REAL NOT NULL
) WITHOUT ROWID;
"""


def cover_urls(book: Book) -> list[str]:
    """URLs d'origine de la jaquette, de la plus grande à la plus petite."""
    urls = [u for u in (book.cover_url, book.thumbnail_url) if u and u.startswith("http")]
    return list(dict.fromkeys(urls))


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
        if urls := cover_urls(merged):
            self.conn.execute(
                "INSERT OR IGNORE INTO covers (hash, urls, updated_at) VALUES (?, ?, ?)",
                (cover_hash(urls), json.dumps(urls), now),
            )
        return merged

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
        self.conn.execute("PRAGMA optimize")

    def stats(self) -> dict[str, int]:
        q = lambda sql: self.conn.execute(sql).fetchone()[0]  # noqa: E731
        return {
            "books": q("SELECT COUNT(*) FROM books"),
            "searches": q("SELECT COUNT(*) FROM searches"),
            "covers_cached": q("SELECT COUNT(*) FROM covers WHERE status = 'ok'"),
            "covers_missing": q("SELECT COUNT(*) FROM covers WHERE status = 'missing'"),
            "covers_bytes": q("SELECT COALESCE(SUM(bytes), 0) FROM covers WHERE status = 'ok'"),
            "db_bytes": self.path.stat().st_size if self.path.exists() else 0,
        }

    def clear(self) -> None:
        """Vide le cache (tests)."""
        self.conn.executescript("DELETE FROM books; DELETE FROM searches; DELETE FROM covers;")

    def close(self) -> None:
        self.conn.close()
