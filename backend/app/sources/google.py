import re

import httpx

from ..models import Book
from ..utils import clean_text, https, normalize_isbn

API = "https://www.googleapis.com/books/v1/volumes"


def _cover(links: dict) -> tuple[str | None, str | None]:
    thumb = links.get("thumbnail") or links.get("smallThumbnail")
    if not thumb:
        return None, None
    thumb = https(thumb).replace("&edge=curl", "")
    big = None
    for k in ("extraLarge", "large", "medium", "small"):
        if links.get(k):
            big = https(links[k]).replace("&edge=curl", "")
            break
    if not big:
        big = re.sub(r"zoom=\d", "zoom=0", thumb)
    return big, thumb


def parse_volume(item: dict) -> Book | None:
    info = item.get("volumeInfo") or {}
    if not info.get("title"):
        return None
    ids = {i.get("type"): normalize_isbn(i.get("identifier")) for i in info.get("industryIdentifiers", [])}
    cover, thumb = _cover(info.get("imageLinks") or {})
    links = {}
    if info.get("infoLink") or info.get("canonicalVolumeLink"):
        links["google_books"] = https(info.get("canonicalVolumeLink") or info["infoLink"])
    return Book(
        id=f"gb-{item['id']}",
        title=info["title"],
        subtitle=info.get("subtitle"),
        authors=info.get("authors", []),
        publisher=info.get("publisher"),
        published_date=info.get("publishedDate"),
        description=clean_text(info.get("description")),
        isbn_13=ids.get("ISBN_13"),
        isbn_10=ids.get("ISBN_10"),
        page_count=info.get("pageCount") or None,
        categories=info.get("categories", []),
        language=info.get("language"),
        cover_url=cover,
        thumbnail_url=thumb,
        sources=["google_books"],
        links=links,
    )


async def search(
    client: httpx.AsyncClient, q: str, isbn: str | None, lang: str | None,
    page: int, limit: int, api_key: str | None,
) -> list[Book]:
    params: dict[str, str | int] = {
        "q": f"isbn:{isbn}" if isbn else q,
        "maxResults": limit,
        "startIndex": (page - 1) * limit,
        "printType": "books",
    }
    if lang and not isbn:
        params["langRestrict"] = lang
    if api_key:
        params["key"] = api_key
    resp = await client.get(API, params=params)
    resp.raise_for_status()
    return [b for b in map(parse_volume, resp.json().get("items", [])) if b]


async def get(client: httpx.AsyncClient, volume_id: str, api_key: str | None) -> Book | None:
    params = {"key": api_key} if api_key else {}
    resp = await client.get(f"{API}/{volume_id}", params=params)
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    return parse_volume(resp.json())
