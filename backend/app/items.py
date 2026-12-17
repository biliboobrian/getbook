"""Items : résultats des recherches web (livre audio, ebook) rattachés au livre qu'ils
contiennent vraiment.

Une recherche « Audiobook » sur un livre ramène souvent d'autres livres (même auteur,
même série…). Chaque résultat devient un item catégorisé — audio ou texte selon le type
de recherche — enregistré en base, et identifié : son titre web est nettoyé (« Livre
audio », « YouTube », « Partie 1 »…), comparé au livre de la page, et sinon cherché dans
les catalogues (titre + auteur) pour trouver le livre qu'il contient."""
import asyncio
import hashlib
import logging
import re
import time
from collections.abc import Awaitable, Callable
from difflib import SequenceMatcher
from typing import Literal

from pydantic import BaseModel

from .db import Database
from .downloads import BookRef, DownloadJob

from .fuzzy import fold, main_title, significant, stem, words
from .models import Book
from .sources.searxng import WebLink, _host

log = logging.getLogger("getbook")

ItemKind = Literal["audio", "text"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id          TEXT PRIMARY KEY,      -- empreinte type + adresse
    kind        TEXT NOT NULL,         -- audio | text
    url         TEXT NOT NULL,
    data        TEXT NOT NULL,         -- résultat web (JSON) : titre, site, extrait, durée, vignette
    book_id     TEXT,                  -- livre identifié (table books), NULL si introuvable
    status      TEXT NOT NULL DEFAULT 'pending',  -- pending | ready (identification faite)
    found_for   TEXT,                  -- livre de la page où le résultat a été trouvé la 1re fois
    created_at  REAL NOT NULL,
    identified_at REAL,
    saved_at    REAL                   -- ajouté à la bibliothèque (NULL : non)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS items_book ON items(book_id);
"""

RETRY_UNKNOWN = 24 * 3600  # résultat non identifié : nouvel essai un jour plus tard


class WebInfo(BaseModel):
    """Résultat web tel que trouvé par la recherche."""
    profile: str
    title: str
    content: str | None = None
    domain: str
    duration: int | None = None
    thumbnail: str | None = None


class Item(BaseModel):
    id: str
    kind: ItemKind
    url: str
    profile: str
    title: str  # titre de la page web
    name: str  # titre nettoyé (sans « Livre audio », « YouTube »…)
    domain: str
    content: str | None = None
    duration: int | None = None  # minutes
    thumbnail: str | None = None
    status: Literal["pending", "ready"]
    saved: bool = False  # ajouté à la bibliothèque (un livre audio préparé y est d'office)
    # par rapport au livre de la page : same = ce livre, other = un autre livre, unknown = non identifié
    match: Literal["same", "other", "unknown"] | None = None
    book: Book | None = None


def item_id(kind: str, url: str) -> str:
    return hashlib.sha1(f"{kind}|{url}".encode()).hexdigest()[:16]


# --- nettoyage des titres web ---
# découpe : « A - B », « A – B », « A | B », « A : B », parenthèses et crochets
_SPLIT = re.compile(r"\s+[-–—•·]\s+|\s*[|:()\[\]`«»\"“”]\s*|\s+[-–—]$|^[-–—]\s+")
# mots qui décrivent le format, la gratuité, la plateforme… et pas le livre
_NOISE = re.compile(
    r"\b(?:au format|en format|format|sur (?:votre )?liseuse|livres?[ -]audios?|audio[ -]?livres?|audio[ -]?books?|audiolivres?|livre lu|lu par\b.*|"
    r"lecture int[ée]grale|version int[ée]grale|texte int[ée]gral|int[ée]grale?s?|complets?|enti[eè]re?s?|"
    r"gratuits?|free|full|unabridged|e-?books?|epub|pdf|kindle|mp3|youtube|podcasts?|"
    r"achat|acheter|t[ée]l[ée]charg\w*|en streaming|streaming|[ée]coute[rz]?|"
    r"narr(?:ated|ation|ateur|atrice)\w*|narration humaine|"
    r"official|officiel(?:le)?|hd|vf|version fran[çc]aise|en fran[çc]ais|french|"
    r"roman|nouvelle|for sleep|pour dormir)\b", re.I)
# repères de partie : « Partie 1 », « Tome 2 », « Livre 3 », « 1/6 », « Part 2 »
_PART = re.compile(r"\b(?:parties?|part|tomes?|livres?|volumes?|vol|chapitres?|chapters?|[ée]pisodes?|ep|cd|disque)"
                   r"\.?\s*\d+(?:\s*(?:/|sur|of)\s*\d+)?\b|\b\d+\s*/\s*\d+\b", re.I)
_GENRES = {"fantasy", "fantaisie", "thriller", "polar", "policier", "horreur", "romance", "jeunesse",
           "science fiction", "science-fiction", "sf", "classique", "classiques", "conte", "contes",
           "poesie", "poemes", "biographie", "histoire", "philosophie", "aventure", "suspense",
           "litterature", "auteur inconnu", "drame", "comedie",
           # mots seuls, restes du nettoyage (« EPUB Livre »)
           "livre", "livres", "book", "books", "audio", "texte", "version", "de", "by", "par"}
# segment fait seulement de ces mots : un genre (« Thriller psychologique », « Roman policier »)
_GENRE_WORDS = {w for g in _GENRES for w in g.replace("-", " ").split()} | {
    "psychologique", "historique", "fantastique", "romantique", "noir", "policiers", "thrillers", "fiction",
    "classic", "classics", "mystery", "horror", "audiobooks", "francais", "francaise", "lecture", "integrale",
    "chapitre", "chapitres", "suite", "fin", "the", "story"}


# petits mots laissés en fin de morceau par le nettoyage
_DANGLING = re.compile(r"(?:\s+(?:à|a|au|aux|de|du|des|en|et|sur|pour|par|in|of|and|the|for|on))+$", re.I)


def _segments(title: str, domain: str) -> list[tuple[str, bool]]:
    """Morceaux utiles du titre web, chacun marqué « repère de partie » ou non."""
    site = fold(domain.split(".")[-2] if domain.count(".") else domain)  # kobo.com → kobo
    out: list[tuple[str, bool]] = []
    for raw in _SPLIT.split(title):
        seg = " ".join(_NOISE.sub(" ", raw).split()).strip(" .,;!-–—/")
        seg = _DANGLING.sub("", seg).strip(" .,;!-–—/")  # « Partie 1 au format ePub à » → « Partie 1 »
        if not seg:
            continue
        folded = fold(seg)
        ws = words(folded)
        if folded in _GENRES or set(ws) <= _GENRE_WORDS or (site and site in ws and len(ws) <= 3):
            continue  # genre seul, nom du site (« Rakuten Kobo France »)
        if not re.search(r"[^\W\d_]", seg):
            continue  # que des chiffres
        is_part = not _PART.sub(" ", seg).strip(" .,;-")
        out.append((seg, is_part))
    return out


def clean_name(title: str, domain: str) -> str:
    """Titre affiché : sans le bruit, repères de partie gardés (ils distinguent les items)."""
    segs = [s for s, _ in _segments(title, domain)]
    return " – ".join(dict.fromkeys(segs)) or title


def catalog_queries(title: str, domain: str) -> list[str]:
    """Requêtes catalogue : titre et auteur sans les repères de partie, puis chaque
    morceau seul (« Titre de Auteur », titre seul…) si la première ne donne rien."""
    segs = [_PART.sub(" ", s) for s, part in _segments(title, domain) if not part]
    segs = list(dict.fromkeys(" ".join(s.split()) for s in segs if s.strip()))
    queries = [" ".join(segs[:3])] + segs[:3]
    return [q[:200] for q in dict.fromkeys(queries) if len(q) >= 2]


def catalog_query(title: str, domain: str) -> str:
    return next(iter(catalog_queries(title, domain)), "")


# --- correspondance avec un livre ---
def surname(book: Book) -> str | None:
    if not book.authors:
        return None
    author = book.authors[0]
    names = words(author.split(",")[0]) if "," in author else words(author)[-1:]
    return max(names, key=len, default=None)


def _found(word: str, found: set[str]) -> bool:
    """Mot présent, ou à une faute de frappe près pour les mots assez longs (les mots
    courts se ressemblent trop : « deux » / « de »)."""
    if word in found:
        return True
    return len(word) >= 5 and any(len(f) >= 4 and SequenceMatcher(None, word, f).ratio() >= 0.8 for f in found)


_PART_NO = re.compile(r"\b(?:parties?|part|tomes?|volumes?|vol)\.?\s*(\d+)\b", re.I)


def part_number(text: str) -> str | None:
    """Numéro de partie / tome : « Les Évadées. Partie 2 » → 2."""
    m = _PART_NO.search(text)
    return m[1].lstrip("0") or "0" if m else None


def matches_book(book: Book, title: str, content: str | None = None) -> bool:
    """Le titre web parle-t-il de ce livre ? Tous les mots du titre principal du livre
    (à une faute près) ; pour un titre d'un seul mot, le nom de l'auteur aussi."""
    needed = [stem(w) for w in significant(main_title(book.title))]
    if not needed:
        return False
    found = {stem(w) for w in words(title)}
    if sum(_found(w, found) for w in needed) / len(needed) < 0.8:
        return False
    if len(needed) >= 2:
        return True
    name = surname(book)
    return bool(name) and stem(name) in {stem(w) for w in words(f"{title} {content or ''}")}


def same_part(book: Book, title: str) -> bool:
    """Pas de numéros de partie / tome contradictoires (« Partie 1 » pour une fiche « Partie 2 »)."""
    mine, web = part_number(f"{book.title} {book.subtitle or ''}"), part_number(title)
    return mine is None or web is None or mine == web


def same_work(a: Book, b: Book) -> bool:
    """Même œuvre : même fiche, ou même titre principal et même auteur (autre édition)."""
    if a.id == b.id or (a.isbn_13 and a.isbn_13 == b.isbn_13):
        return True
    ta, tb = " ".join(significant(main_title(a.title))), " ".join(significant(main_title(b.title)))
    if not ta or ta != tb:
        return False
    sa, sb = surname(a), surname(b)
    return not sa or not sb or sa == sb


def best_match(books: list[Book], title: str, content: str | None) -> Book | None:
    """Livre du catalogue que le titre web désigne : d'abord ceux dont l'auteur est cité
    (une fiche de lecture « X de Marc Levy » par un autre auteur passe après), puis celui
    dont le titre vient le plus loin dans le titre web — la série d'abord, le volume ensuite
    (« Le Seigneur des anneaux : Livre 3 (Les Deux Tours) » → « Les Deux Tours ») —, puis
    l'ordre du catalogue."""
    web = [stem(w) for w in words(title)]
    found = [(n, b) for n, b in enumerate(books) if matches_book(b, title, content)]
    if not found:
        return None

    def rank(entry: tuple[int, Book]) -> tuple[bool, bool, int, int]:
        n, b = entry
        name = surname(b)
        first = next((i for i, w in enumerate(web) if w in {stem(x) for x in significant(main_title(b.title))}), 0)
        return bool(name) and stem(name) in web, same_part(b, title), first, -n
    return max(found, key=rank)[1]


# Recherche catalogue fournie par l'application : (requête, langue) → livres triés
Search = Callable[[str, str | None], Awaitable[list[Book]]]


class ItemStore:
    def __init__(self, db: Database, search: Search) -> None:
        self.db = db
        self.search = search
        self.tasks: dict[str, asyncio.Task] = {}
        self.slot = asyncio.Semaphore(2)  # catalogues interrogés pour 2 items à la fois
        db.conn.executescript(SCHEMA)
        columns = {r[1] for r in db.conn.execute("PRAGMA table_info(items)")}
        if "saved_at" not in columns:  # base d'une version précédente
            db.conn.execute("ALTER TABLE items ADD COLUMN saved_at REAL")

    # --- base ---
    def _rows(self, ids: list[str]) -> dict[str, dict]:
        if not ids:
            return {}
        marks = ",".join("?" * len(ids))
        rows = self.db.conn.execute(f"SELECT * FROM items WHERE id IN ({marks})", ids).fetchall()
        return {r["id"]: dict(r) for r in rows}

    def _save_links(self, kind: str, profile: str, links: list[WebLink], page: Book) -> list[dict]:
        """Enregistre les résultats (nouveaux ou mis à jour) ; ceux qui désignent le livre
        de la page sont identifiés tout de suite."""
        def work() -> list[dict]:
            now = time.time()
            c = self.db.conn
            for link in links:
                iid = item_id(kind, link.url)
                info = WebInfo(profile=profile, title=link.title, content=link.content, domain=link.domain,
                               duration=link.duration, thumbnail=link.thumbnail).model_dump_json()
                c.execute(
                    "INSERT INTO items (id, kind, url, data, found_for, created_at) VALUES (?, ?, ?, ?, ?, ?)"
                    " ON CONFLICT(id) DO UPDATE SET data = excluded.data",
                    (iid, kind, link.url, info, page.id, now))
                if matches_book(page, link.title, link.content) and same_part(page, link.title):
                    c.execute("UPDATE items SET book_id = ?, status = 'ready', identified_at = ?"
                              " WHERE id = ? AND (status = 'pending' OR book_id IS NULL)", (page.id, now, iid))
            rows = self._rows([item_id(kind, link.url) for link in links])
            return [rows[item_id(kind, link.url)] for link in links]
        return self.db._tx(work)

    def _books(self, ids: set[str]) -> dict[str, Book]:
        return {b.id: b for b in self.db._books_by_ids(sorted(ids))}

    def _set_book(self, iid: str, book_id: str | None) -> None:
        self.db.conn.execute("UPDATE items SET book_id = ?, status = 'ready', identified_at = ? WHERE id = ?",
                             (book_id, time.time(), iid))

    # --- identification ---
    def _schedule(self, row: dict, lang: str | None) -> None:
        iid = row["id"]
        if iid in self.tasks:
            return
        info = WebInfo.model_validate_json(row["data"])
        task = asyncio.create_task(self._identify(iid, info, lang))
        self.tasks[iid] = task
        task.add_done_callback(lambda _: self.tasks.pop(iid, None))

    async def _identify(self, iid: str, info: WebInfo, lang: str | None) -> None:
        async with self.slot:
            book = None
            try:
                for query in catalog_queries(info.title, info.domain)[:3]:
                    for language in dict.fromkeys([lang, None]):  # langue de l'utilisateur, puis toutes
                        if book := best_match(await self.search(query, language), info.title, info.content):
                            break
                    if book:
                        break
            except Exception as exc:  # catalogues en panne : nouvel essai plus tard
                log.warning("Identification de « %s » en erreur : %r", info.title, exc)
            await self.db.run(self._set_book, iid, book.id if book else None)

    # --- lecture ---
    def _item(self, row: dict, books: dict[str, Book], page: Book | None) -> Item:
        info = WebInfo.model_validate_json(row["data"])
        book = books.get(row["book_id"]) if row["book_id"] else None
        pending = row["status"] == "pending"
        match = None
        if page is not None and not pending:
            if (book and same_work(book, page)) or matches_book(page, info.title, info.content):
                match = "same"
            else:
                match = "other" if book else "unknown"
        return Item(id=row["id"], kind=row["kind"], url=row["url"], profile=info.profile, title=info.title,
                    name=clean_name(info.title, info.domain), domain=info.domain, content=info.content,
                    duration=info.duration, thumbnail=info.thumbnail,
                    status="pending" if pending else "ready", match=match, book=book,
                    saved=row.get("saved_at") is not None)

    async def for_links(self, kind: ItemKind, profile: str, links: list[WebLink], page: Book,
                        lang: str | None) -> list[Item]:
        """Items des résultats d'une recherche web, dans l'ordre des résultats ; ceux qui
        restent à identifier le sont en tâche de fond (état « pending »)."""
        rows = await self.db.run(self._save_links, kind, profile, links, page)
        now = time.time()
        for row in rows:
            stale = (row["status"] == "ready" and row["book_id"] is None
                     and (row["identified_at"] or 0) < now - RETRY_UNKNOWN)
            if row["status"] == "pending" or stale:
                if stale:
                    row["status"] = "pending"
                self._schedule(row, lang)
        books = await self.db.run(self._books, {r["book_id"] for r in rows if r["book_id"]} | {page.id})
        books.setdefault(page.id, page)
        return [self._item(r, books, page) for r in rows]

    async def get(self, iid: str) -> Item | None:
        rows = await self.db.run(self._rows, [iid])
        row = rows.get(iid)
        if not row:
            return None
        books = await self.db.run(self._books, {row["book_id"]} if row["book_id"] else set())
        return self._item(row, books, None)

    # --- bibliothèque ---
    def _save(self, iid: str, saved: bool) -> bool:
        cur = self.db.conn.execute("UPDATE items SET saved_at = ? WHERE id = ?",
                                   (time.time() if saved else None, iid))
        return cur.rowcount > 0

    async def save(self, iid: str, saved: bool) -> Item | None:
        """Ajoute l'item à la bibliothèque (ou l'en retire)."""
        if not await self.db.run(self._save, iid, saved):
            return None
        return await self.get(iid)

    def _ensure_audio(self, jobs: list[DownloadJob]) -> list[dict]:
        """Item audio de chaque livre audio préparé (fichiers préparés avant les items
        compris) ; livre du téléchargement repris s'il est connu."""
        def resolve(ref: BookRef | None) -> str | None:
            found = self.db.get_book(ref.key) if ref else None
            return found[0].id if found else None

        def work() -> list[dict]:
            c = self.db.conn
            now = time.time()
            for job in jobs:
                iid = item_id("audio", job.url)
                if c.execute("SELECT 1 FROM items WHERE id = ?", (iid,)).fetchone():
                    if job.book and (bid := resolve(job.book)):
                        c.execute("UPDATE items SET book_id = ?, status = 'ready', identified_at = ?"
                                  " WHERE id = ? AND book_id IS NULL", (bid, now, iid))
                    continue
                bid = resolve(job.book)
                info = WebInfo(profile="", title=job.title or job.url, domain=_host(job.url))
                c.execute("INSERT INTO items (id, kind, url, data, book_id, status, created_at, identified_at)"
                          " VALUES (?, 'audio', ?, ?, ?, ?, ?, ?)",
                          (iid, job.url, info.model_dump_json(), bid, "ready" if bid else "pending",
                           now, now if bid else None))
            rows = self._rows([item_id("audio", j.url) for j in jobs])
            return [rows[item_id("audio", j.url)] for j in jobs]
        return self.db._tx(work)

    def _saved_rows(self) -> list[dict]:
        return [dict(r) for r in self.db.conn.execute(
            "SELECT * FROM items WHERE saved_at IS NOT NULL ORDER BY saved_at DESC").fetchall()]

    async def library(self, jobs: list[DownloadJob]) -> list[tuple[Item, DownloadJob | None, float]]:
        """Bibliothèque : livres audio préparés sur le serveur, puis items ajoutés à la main
        (ebooks, livres audio d'autres sites) ; un livre en audio et en ebook y est deux fois."""
        audio = await self.db.run(self._ensure_audio, jobs)
        saved = await self.db.run(self._saved_rows)
        for row in audio:
            if row["status"] == "pending" and row["id"] not in self.tasks:
                self._schedule(row, None)
        rows = audio + [r for r in saved if r["id"] not in {a["id"] for a in audio}]
        books = await self.db.run(self._books, {r["book_id"] for r in rows if r["book_id"]})
        out: list[tuple[Item, DownloadJob | None, float]] = [
            (self._item(r, books, None), job, r["created_at"]) for r, job in zip(audio, jobs)]
        out += [(self._item(r, books, None), None, r["saved_at"]) for r in rows[len(audio):]]
        return out

    def clear(self) -> None:
        self.db.conn.execute("DELETE FROM items")
