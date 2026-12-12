import re
import unicodedata
from itertools import zip_longest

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


def _interleave(lists: tuple[list[Book], ...]) -> list[Book]:
    """1er de chaque source, puis 2e de chaque source, etc."""
    return [b for rank in zip_longest(*lists) for b in rank if b is not None]


def merge(*lists: list[Book]) -> list[Book]:
    """Fusionne les résultats des sources (entrelacés par rang), sans doublons."""
    out: list[Book] = []
    index: dict[str, Book] = {}
    for book in _interleave(lists):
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


OL_COVER = "https://covers.openlibrary.org/b/isbn/{isbn}-{size}.jpg?default=false"


def add_isbn_covers(books: list[Book]) -> list[Book]:
    """Jaquette Open Library par ISBN pour les livres qui n'en ont pas
    (404 si elle n'existe pas : le front affiche alors un visuel par défaut)."""
    for b in books:
        isbn = b.isbn_13 or b.isbn_10
        if isbn and not b.cover_url:
            b.cover_url = OL_COVER.format(isbn=isbn, size="L")
            b.thumbnail_url = b.thumbnail_url or OL_COVER.format(isbn=isbn, size="M")
    return books
