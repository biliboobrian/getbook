"""Jaquettes : téléchargées une fois à la première demande, compressées en WebP
(grande + vignette), stockées sur disque et servies avec un cache navigateur long."""
import asyncio
import hashlib
import io
import json
import logging
import os
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from PIL import Image, ImageOps, ImageStat

from .db import Database, cover_hash, cover_urls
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


def _throttle(url: str) -> Throttle:
    host = urlsplit(url).hostname or ""
    if host not in _throttles:
        _throttles[host] = Throttle(f"Jaquettes {host}", min_interval=0.1, pause=300)
    return _throttles[host]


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
        for url in urls:
            try:
                resp = await _throttle(url).get(client, url)
            except (httpx.HTTPError, SourcePaused) as exc:
                log.info("Jaquette %s : %r", url, exc)
                temporary_failure = True
                continue
            if resp.status_code in (429, 503) or resp.status_code >= 500 and "bnf" not in url:
                temporary_failure = True
                continue
            if resp.status_code != 200 or not resp.headers.get("content-type", "").startswith("image/"):
                continue  # BnF : 500 = pas de jaquette ; OL : 404
            if len(resp.content) > MAX_DOWNLOAD or hashlib.md5(resp.content).hexdigest() in PLACEHOLDERS:
                continue
            try:
                variants = await asyncio.to_thread(compress, resp.content)
            except Exception as exc:  # image illisible
                log.info("Jaquette illisible %s : %r", url, exc)
                continue
            if not variants:
                continue
            for key, data in variants.items():
                target = self.path(h, key)
                self.dir.mkdir(parents=True, exist_ok=True)
                target.parent.mkdir(parents=True, exist_ok=True)
                tmp = target.with_suffix(".tmp")
                tmp.write_bytes(data)
                os.replace(tmp, target)  # écriture atomique
            await self.db.run(self.db.set_cover, h, "ok", sum(map(len, variants.values())))
            return self.path(h, size)

        retry = RETRY_ERROR if temporary_failure else RETRY_MISSING
        await self.db.run(self.db.set_cover, h, "missing", None, time.time() + retry)
        return None
