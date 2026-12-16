"""Jaquettes : téléchargées une fois à la première demande, compressées en WebP
(grande + vignette), stockées sur disque et servies avec un cache navigateur long."""
import asyncio
import hashlib
import io
import json
import logging
import os
import re
import time
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
from PIL import Image, ImageOps, ImageStat

from .db import OL_TITLE_SEARCH, Database, cover_hash, cover_urls
from .fuzzy import fold, main_title, words
from .models import Book
from .sources import bnf
from .utils import SourcePaused, Throttle

log = logging.getLogger("getbook.covers")

# taille max (px) et qualité WebP de chaque variante
SIZES = {"l": (600, 900, 80), "s": (220, 330, 72)}
MAX_DOWNLOAD = 15 * 1024 * 1024
MIN_SIDE = 60  # plus petit : image « pas de couverture » des sources
# Images génériques de Google Books (« image not available », livre gris), par zoom (md5)
PLACEHOLDERS = {
    "e89e0e364e83c0ecfba5da41007c9a2c", "a64fa89d7ebc97075c1d363fc5fea71f",
    "d7c21c65fc861fc5128753e9e091b23c", "1fe98bd081e1f98c8193d52c74cf2ad2",
}
# Image uniforme (peu de couleur ET peu de contraste) : visuel générique, pas une jaquette
FLAT_SATURATION = 35
FLAT_CONTRAST = 25
RETRY_MISSING = 7 * 24 * 3600  # jaquette inexistante : on ne redemande pas avant 7 jours
RETRY_ERROR = 15 * 60  # source en panne : nouvel essai dans 15 min

_throttles: dict[str, Throttle] = {"catalogue.bnf.fr": bnf.throttle}  # même serveur que l'API BnF
_locks: dict[str, asyncio.Lock] = {}
# Open Library : une jaquette demandée par ISBN est limitée (100 / 5 min, puis refus) ;
# par identifiant, elle ne l'est pas. L'identifiant est lu dans la notice de l'édition.
OL_ISBN_COVER = re.compile(r"^https://covers\.openlibrary\.org/b/isbn/([0-9X]+)-L\.jpg")
OL_ID_COVER = "https://covers.openlibrary.org/b/id/{id}-L.jpg"
OL_EDITION = "https://openlibrary.org/isbn/{isbn}.json"
TITLE_MATCH = 0.85  # ressemblance minimale des titres pour accepter la jaquette d'une autre fiche


class Unavailable(Exception):
    """Source momentanément indisponible : nouvel essai plus tard."""


def _throttle(url: str) -> Throttle:
    host = urlsplit(url).hostname or ""
    if host not in _throttles:
        # Open Library refuse les rafales (API comme images) : requêtes espacées
        interval = {"openlibrary.org": 0.5, "covers.openlibrary.org": 0.3}.get(host, 0.1)
        _throttles[host] = Throttle(f"Jaquettes {host}", min_interval=interval, pause=300)
    return _throttles[host]


def _title_like(a: str, b: str) -> bool:
    a, b = fold(main_title(a)).strip(), fold(main_title(b)).strip()
    return SequenceMatcher(None, a, b).ratio() >= TITLE_MATCH


def pick_cover(docs: list[dict], title: str, author: str) -> int | None:
    """Jaquette d'un résultat de recherche Open Library : même titre (à peu près)
    et même auteur, sinon aucune (mieux vaut pas de jaquette qu'une fausse)."""
    for doc in docs:
        cover = doc.get("cover_i")
        if not cover or cover <= 0 or not _title_like(doc.get("title") or "", title):
            continue
        if author in words(" ".join(doc.get("author_name") or [])):
            return cover
    return None


async def _api_json(client: httpx.AsyncClient, url: str) -> dict | None:
    """JSON d'une API Open Library ; None si absent, Unavailable si la source refuse."""
    resp = await _throttle(url).get(client, url)
    if resp.status_code in (429, 503) or resp.status_code >= 500:
        raise Unavailable(url)
    if resp.status_code != 200:
        return None
    try:
        return resp.json()
    except ValueError:
        return None


async def _images(client: httpx.AsyncClient, url: str) -> list[str]:
    """Adresse candidate → adresse(s) d'image à télécharger."""
    if m := OL_ISBN_COVER.match(url):
        edition = await _api_json(client, OL_EDITION.format(isbn=m[1]))
        ids = [c for c in (edition or {}).get("covers") or [] if isinstance(c, int) and c > 0]
        return [OL_ID_COVER.format(id=ids[0])] if ids else []
    if url.startswith(OL_TITLE_SEARCH):
        params = parse_qs(urlsplit(url).query)
        found = await _api_json(client, url)
        cover = pick_cover((found or {}).get("docs") or [], params["title"][0], params["author"][0])
        return [OL_ID_COVER.format(id=cover)] if cover else []
    return [url]


def localize(book: Book, missing: set[str] = frozenset()) -> Book:
    """Copie de la fiche dont les jaquettes pointent vers le cache local ; sans jaquette
    si elle est déjà connue comme introuvable (évite des 404 côté navigateur)."""
    urls = cover_urls(book)
    if not urls:
        return book
    h = cover_hash(urls)
    if h in missing:
        return book.model_copy(update={"cover_url": None, "thumbnail_url": None})
    return book.model_copy(update={"cover_url": f"/api/covers/{h}-l.webp",
                                   "thumbnail_url": f"/api/covers/{h}-s.webp"})


def is_flat(im: Image.Image) -> bool:
    small = im.copy()
    small.thumbnail((100, 150))
    saturation = ImageStat.Stat(small.convert("HSV")).mean[1]
    contrast = sum(ImageStat.Stat(small).stddev) / 3
    return saturation < FLAT_SATURATION and contrast < FLAT_CONTRAST


def compress(data: bytes) -> dict[str, bytes] | None:
    """Image source → WebP par taille ; None si ce n'est pas une vraie jaquette."""
    with Image.open(io.BytesIO(data)) as im:
        im.load()
        if min(im.size) < MIN_SIDE:
            return None
        im = ImageOps.exif_transpose(im)
        if im.mode in ("RGBA", "LA", "P"):
            rgba = im.convert("RGBA")
            bg = Image.new("RGB", rgba.size, "white")
            bg.paste(rgba, mask=rgba.getchannel("A"))
            im = bg
        else:
            im = im.convert("RGB")
        if is_flat(im):
            return None
        out = {}
        for key, (w, h, quality) in SIZES.items():
            variant = im.copy()
            variant.thumbnail((w, h), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            variant.save(buf, "WEBP", quality=quality, method=6)
            out[key] = buf.getvalue()
        return out


class CoverStore:
    def __init__(self, db: Database, directory: Path) -> None:
        self.db = db
        self.dir = directory
        self.dir.mkdir(parents=True, exist_ok=True)

    def path(self, h: str, size: str) -> Path:
        return self.dir / h[:2] / f"{h}-{size}.webp"

    async def get(self, client: httpx.AsyncClient, h: str, size: str) -> Path | None:
        """Chemin du fichier WebP, téléchargé et compressé si besoin ; None si indisponible."""
        path = self.path(h, size)
        if path.exists():
            return path
        lock = _locks.setdefault(h, asyncio.Lock())
        async with lock:  # une seule récupération par jaquette, même si demandée en rafale
            if path.exists():
                return path
            row = await self.db.run(self.db.get_cover, h)
            if row is None:
                return None
            if row["status"] == "missing" and (row["retry_at"] or 0) > time.time():
                return None
            return await self._fetch(client, h, size, json.loads(row["urls"]))

    async def _fetch(self, client: httpx.AsyncClient, h: str, size: str, urls: list[str]) -> Path | None:
        temporary_failure = False
        for candidate in urls:
            try:
                images = await _images(client, candidate)
            except (httpx.HTTPError, SourcePaused, Unavailable) as exc:
                log.info("Jaquette %s : %r", candidate, exc)
                temporary_failure = True
                continue
            for url in images:
                found, temporary = await self._download(client, url)
                temporary_failure |= temporary
                if found:
                    return await self._store(h, size, found)

        retry = RETRY_ERROR if temporary_failure else RETRY_MISSING
        await self.db.run(self.db.set_cover, h, "missing", None, time.time() + retry)
        return None

    async def _download(self, client: httpx.AsyncClient, url: str) -> tuple[dict[str, bytes] | None, bool]:
        """(variantes WebP, échec temporaire) pour une adresse d'image."""
        try:
            resp = await _throttle(url).get(client, url)
        except (httpx.HTTPError, SourcePaused) as exc:
            log.info("Jaquette %s : %r", url, exc)
            return None, True
        if resp.status_code in (429, 503) or resp.status_code >= 500 and "bnf" not in url:
            return None, True
        if resp.status_code != 200 or not resp.headers.get("content-type", "").startswith("image/"):
            return None, False  # BnF : 500 = pas de jaquette ; OL : 404
        if len(resp.content) > MAX_DOWNLOAD or hashlib.md5(resp.content).hexdigest() in PLACEHOLDERS:
            return None, False
        try:
            return await asyncio.to_thread(compress, resp.content), False
        except Exception as exc:  # image illisible
            log.info("Jaquette illisible %s : %r", url, exc)
            return None, False

    async def _store(self, h: str, size: str, variants: dict[str, bytes]) -> Path:
        for key, data in variants.items():
            target = self.path(h, key)
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(".tmp")
            tmp.write_bytes(data)
            os.replace(tmp, target)  # écriture atomique
        await self.db.run(self.db.set_cover, h, "ok", sum(map(len, variants.values())))
        return self.path(h, size)
