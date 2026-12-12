"""SearXNG (instance privée) : recherche web des versions ebook / livre audio d'un livre."""
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel

from ..fuzzy import main_title
from ..models import Book

# Sites de téléchargement illégal : écartés des résultats
BLOCKED = ("libgen", "z-lib", "zlibrary", "1lib.", "annas-archive", "singlelogin", "pdfdrive",
           "oceanofpdf", "epublibre", "ebook-gratuit", "audiobookbay", "tokybook", "goldenaudiobook")

QUERIES = {
    "ebook": {"fr": "{book} ebook epub", "en": "{book} ebook epub"},
    "audiobook": {"fr": "{book} livre audio", "en": "{book} audiobook"},
}


class WebLink(BaseModel):
    title: str
    url: str
    content: str | None = None
    domain: str


class WebLinks(BaseModel):
    kind: str
    query: str
    results: list[WebLink]


def build_queries(book: Book, kind: str, lang: str) -> list[str]:
    """Titre exact entre guillemets, puis sans guillemets si rien n'est trouvé."""
    title = main_title(book.title)
    author = [book.authors[0]] if book.authors else []
    template = QUERIES[kind].get(lang, QUERIES[kind]["en"])
    return [template.format(book=" ".join([f'"{title}"', *author])),
            template.format(book=" ".join([title, *author]))]


def blocked(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return any(b in host for b in BLOCKED)


async def search(client: httpx.AsyncClient, base_url: str, query: str, lang: str, limit: int = 15) -> list[WebLink]:
    resp = await client.get(f"{base_url.rstrip('/')}/search", params={
        "q": query, "format": "json", "language": lang, "categories": "general",
    })
    resp.raise_for_status()
    out, seen = [], set()
    for r in resp.json().get("results", []):
        url = r.get("url")
        if not url or url in seen or blocked(url):
            continue
        seen.add(url)
        out.append(WebLink(title=r.get("title") or url, url=url, content=r.get("content") or None,
                           domain=(urlsplit(url).hostname or "").removeprefix("www.")))
        if len(out) >= limit:
            break
    return out
