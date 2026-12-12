import html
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
