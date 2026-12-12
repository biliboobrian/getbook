import asyncio
import html
import logging
import re
import time
from typing import Any

_TAG_BREAK = re.compile(r"<\s*(br|/p|/div|/li)\s*/?>", re.I)
_TAG = re.compile(r"<[^>]+>")


def clean_text(value: str | None) -> str | None:
    """Supprime le HTML d'un synopsis et normalise les espaces."""
    if not value:
        return None
    text = _TAG_BREAK.sub("\n", value)
    text = html.unescape(_TAG.sub("", text))
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    return text or None


def normalize_isbn(value: str | None) -> str | None:
    if not value:
        return None
    s = re.sub(r"[^0-9Xx]", "", value).upper()
    return s if len(s) in (10, 13) else None


def isbn10_to_13(isbn10: str) -> str:
    core = "978" + isbn10[:9]
    total = sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(core))
    return core + str((10 - total % 10) % 10)


def looks_like_isbn(q: str) -> str | None:
    s = normalize_isbn(q)
    if s and (s.isdigit() or (len(s) == 10 and s[:9].isdigit())):
        return s
    return None


def https(url: str | None) -> str | None:
    if url and url.startswith("http://"):
        return "https://" + url[len("http://"):]
    return url


class TTLCache:
    def __init__(self, ttl: int, max_size: int = 500) -> None:
        self.ttl = ttl
        self.max_size = max_size
        self.data: dict[Any, tuple[float, Any]] = {}

    def get(self, key: Any) -> Any | None:
        item = self.data.get(key)
        if item and item[0] > time.monotonic():
            return item[1]
        self.data.pop(key, None)
        return None

    def set(self, key: Any, value: Any) -> None:
        if len(self.data) >= self.max_size:
            self.data.pop(next(iter(self.data)))
        self.data[key] = (time.monotonic() + self.ttl, value)


class SourcePaused(Exception):
    """Source mise en pause après des refus : on ne l'appelle pas pour l'instant."""

    def __init__(self, source: str) -> None:
        super().__init__(f"{source} en pause")
        self.source = source


class Throttle:
    """Ménage un serveur externe : une requête à la fois, espacées d'au moins
    `min_interval` s ; pause de `pause` s après un refus (connexion coupée, 429, 503)."""

    def __init__(self, name: str, min_interval: float = 0.5, pause: float = 300) -> None:
        self.name = name
        self.min_interval = min_interval
        self.pause_seconds = pause
        self.lock = asyncio.Lock()
        self.last_call = 0.0
        self.paused_until = 0.0

    def check(self) -> None:
        if time.monotonic() < self.paused_until:
            raise SourcePaused(self.name)

    def pause(self) -> None:
        self.paused_until = time.monotonic() + self.pause_seconds
        logging.getLogger("getbook").warning("%s : refus, pause de %s s", self.name, self.pause_seconds)

    def reset(self) -> None:
        self.last_call = self.paused_until = 0.0

    async def get(self, client, url: str, **kwargs):
        """GET ménagé ; lève SourcePaused si la source est en pause."""
        import httpx

        self.check()
        async with self.lock:
            self.check()
            wait = self.last_call + self.min_interval - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            try:
                resp = await client.get(url, **kwargs)
            except (httpx.ConnectError, httpx.ReadError, httpx.ConnectTimeout):
                self.pause()
                raise
            finally:
                self.last_call = time.monotonic()
        if resp.status_code in (429, 503):
            self.pause()
        return resp
