"""Wikipédia : résumé de l'article consacré à un livre, pour compléter le synopsis.
Wikimedia exige un contact dans le User-Agent (variable CONTACT), sinon non utilisée."""
from urllib.parse import quote

import httpx

from ..fuzzy import fold, significant
from ..models import Book
from ..utils import Throttle

throttle = Throttle("Wikipédia", min_interval=0.2, pause=300)
# Mots attendus dans la description courte d'un article sur un livre
BOOK_HINTS = ("roman", "livre", "recueil", "nouvelle", "essai", "bande dessinee", "manga",
              "novel", "book", "oeuvre", "conte", "saga", "trilogie", "serie")


async def summary(client: httpx.AsyncClient, book: Book, lang: str) -> tuple[str, str] | None:
    """(résumé, url) de l'article Wikipédia du livre, ou None si rien de fiable."""
    base = f"https://{lang}.wikipedia.org"
    query = " ".join([book.title, *(book.authors[:1])])
    resp = await throttle.get(client, f"{base}/w/api.php", params={
        "action": "query", "list": "search", "srsearch": query, "srlimit": 3, "format": "json",
    })
    resp.raise_for_status()
    title_words = set(significant(book.title.split(".")[0]))
    for hit in resp.json().get("query", {}).get("search", []):
        # le titre de l'article doit reprendre le titre du livre
        if not title_words or not title_words <= set(significant(hit["title"])):
            continue
        r = await throttle.get(client, f"{base}/api/rest_v1/page/summary/{quote(hit['title'].replace(' ', '_'))}")
        if r.status_code != 200:
            continue
        data = r.json()
        desc = fold(data.get("description") or "")
        extract = (data.get("extract") or "").strip()
        author_ok = not book.authors or fold(book.authors[0].split()[-1]) in fold(extract + " " + desc)
        if extract and author_ok and any(h in desc or h in fold(extract[:200]) for h in BOOK_HINTS):
            url = data.get("content_urls", {}).get("desktop", {}).get("page") or f"{base}/wiki/{quote(hit['title'])}"
            return extract, url
    return None
