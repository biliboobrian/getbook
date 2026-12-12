import re
import unicodedata

from .models import Book
from .utils import isbn10_to_13


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def _keys(b: Book) -> list[str]:
    keys = []
    isbn = b.isbn_13 or (isbn10_to_13(b.isbn_10) if b.isbn_10 and b.isbn_10[:9].isdigit() else None)
    if isbn:
        keys.append(f"isbn:{isbn}")
    if b.authors:
        keys.append(f"ta:{_norm(b.title)}|{_norm(b.authors[0])}")
    return keys


def _fill(target: Book, other: Book) -> None:
    """Complète les champs vides de target avec ceux de other."""
    for field in Book.model_fields:
        if field in ("id", "sources", "links"):
            continue
        if not getattr(target, field) and getattr(other, field):
            setattr(target, field, getattr(other, field))
    target.sources = list(dict.fromkeys(target.sources + other.sources))
    target.links = {**other.links, **target.links}


def merge(*lists: list[Book]) -> list[Book]:
    """Fusionne les résultats (ordre de priorité = ordre des listes), sans doublons."""
    out: list[Book] = []
    index: dict[str, Book] = {}
    for books in lists:
        for book in books:
            keys = _keys(book)
            existing = next((index[k] for k in keys if k in index), None)
            if existing:
                _fill(existing, book)
            else:
                existing = book.model_copy(deep=True)
                out.append(existing)
            for k in _keys(existing):
                index.setdefault(k, existing)
    return out
