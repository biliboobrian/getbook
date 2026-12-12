import httpx

from ..models import Book
from ..utils import clean_text, normalize_isbn

BASE = "https://openlibrary.org"
COVERS = "https://covers.openlibrary.org/b/id"
FIELDS = (
    "key,title,subtitle,author_name,publisher,first_publish_year,publish_date,"
    "isbn,cover_i,number_of_pages_median,subject,language,"
    "editions,editions.key,editions.title,editions.publisher,editions.isbn,editions.publish_date,"
    "editions.language,editions.cover_i"
)
# Codes de langue Open Library (ISO 639-2) pour les codes courts courants
LANGS = {"fr": "fre", "en": "eng", "de": "ger", "es": "spa", "it": "ita", "pt": "por"}


def parse_doc(doc: dict, lang: str | None = None) -> Book | None:
    if not doc.get("title") or not doc.get("key"):
        return None
    work = doc["key"].rsplit("/", 1)[-1]
    # Édition la plus pertinente (dans la langue demandée) : éditeur, ISBN, date, jaquette
    ed = ((doc.get("editions") or {}).get("docs") or [{}])[0]
    src = ed if ed.get("isbn") or ed.get("publisher") else doc
    isbns = [i for i in map(normalize_isbn, src.get("isbn", [])) if i]
    cover_id = ed.get("cover_i") or doc.get("cover_i")
    # Titre de l'édition si elle est dans la langue demandée (ex. titre français)
    title = doc["title"]
    if lang in LANGS and LANGS[lang] in ed.get("language", []) and ed.get("title"):
        title = ed["title"]
    year = (ed.get("publish_date") or [None])[0] or doc.get("first_publish_year")
    return Book(
        id=f"ol-{work}",
        title=title,
        subtitle=doc.get("subtitle"),
        authors=doc.get("author_name", []),
        publisher=(src.get("publisher") or [None])[0],
        published_date=str(year) if year else None,
        isbn_13=next((i for i in isbns if len(i) == 13), None),
        isbn_10=next((i for i in isbns if len(i) == 10), None),
        page_count=doc.get("number_of_pages_median"),
        categories=doc.get("subject", [])[:8],
        language=(ed.get("language") or doc.get("language") or [None])[0],
        cover_url=f"{COVERS}/{cover_id}-L.jpg" if cover_id else None,
        thumbnail_url=f"{COVERS}/{cover_id}-M.jpg" if cover_id else None,
        sources=["openlibrary"],
        links={"openlibrary": f"{BASE}{ed.get('key') or doc['key']}"},
        openlibrary_work=work,
    )


async def search(
    client: httpx.AsyncClient, q: str, isbn: str | None, lang: str | None,
    page: int, limit: int,
) -> list[Book]:
    params: dict[str, str | int] = {"limit": limit, "page": page, "fields": FIELDS}
    if isbn:
        params["isbn"] = isbn
    else:
        params["q"] = q
        if lang in LANGS:
            params["lang"] = lang  # priorise les éditions dans cette langue
    resp = await client.get(f"{BASE}/search.json", params=params)
    resp.raise_for_status()
    return [b for d in resp.json().get("docs", []) if (b := parse_doc(d, lang))]


async def get(client: httpx.AsyncClient, work: str, lang: str | None) -> Book | None:
    params: dict[str, str] = {"q": f"key:/works/{work}", "fields": FIELDS}
    if lang in LANGS:
        params["lang"] = lang
    resp = await client.get(f"{BASE}/search.json", params=params)
    resp.raise_for_status()
    docs = resp.json().get("docs", [])
    return parse_doc(docs[0], lang) if docs else None


async def work_description(client: httpx.AsyncClient, work: str) -> str | None:
    resp = await client.get(f"{BASE}/works/{work}.json")
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    desc = resp.json().get("description")
    if isinstance(desc, dict):
        desc = desc.get("value")
    return clean_text(desc)
