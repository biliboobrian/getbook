"""Catalogue général de la BnF (API SRU, Dublin Core) : dépôt légal, très complet
pour les livres publiés en France, y compris les nouveautés."""
import re
import xml.etree.ElementTree as ET

import httpx

from ..models import Book
from ..utils import normalize_isbn

API = "https://catalogue.bnf.fr/api/SRU"
COVER = "https://catalogue.bnf.fr/couverture?appName=NE&idArk={ark}&couverture=1"
SRW = "{http://www.loc.gov/zing/srw/}"
DC = "{http://purl.org/dc/elements/1.1/}"
# Codes ISO 639-2 BnF ↔ codes courts
LANGS = {"fr": "fre", "en": "eng", "de": "ger", "es": "spa", "it": "ita", "pt": "por"}
SHORT = {v: k for k, v in LANGS.items()}


def _clean_person(value: str) -> str:
    """« Lévy, Marc (1961-....). Auteur du texte » → « Marc Lévy »."""
    name = re.split(r"\s*\(|\.\s+(?:Auteur|Illustrateur|Traducteur|Éditeur)", value)[0].strip(" .")
    if "," in name:
        last, first = (p.strip() for p in name.split(",", 1))
        name = f"{first} {last}".strip()
    return name


def _clean_title(value: str) -> str:
    return re.split(r"\s+/\s+", value)[0].strip(" .:")


def _clean_publisher(value: str) -> str:
    return re.sub(r"\s*\([^)]*\)\s*$", "", value).strip()


def _cql_escape(q: str) -> str:
    return re.sub(r'["\\]', " ", q).strip()


def parse_record(rec: ET.Element) -> Book | None:
    def all_(tag: str) -> list[str]:
        return [e.text.strip() for e in rec.iter(DC + tag) if e.text and e.text.strip()]

    titles = all_("title")
    if not titles:
        return None
    idents = all_("identifier")
    url = next((i for i in idents if i.startswith("http")), None)
    ark_match = re.search(r"ark:/12148/(\w+)", url or "")
    if not ark_match:
        return None
    ark = ark_match.group(1)
    isbns = [n for i in idents if i.upper().startswith("ISBN") if (n := normalize_isbn(i[4:]))]
    pages = next((m.group(1) for f in all_("format") if (m := re.search(r"(\d+)\s*(?:p\.|pages)", f))), None)
    lang = (all_("language") or [None])[0]
    return Book(
        id=f"bnf-{ark}",
        title=_clean_title(titles[0]),
        authors=list(dict.fromkeys(_clean_person(c) for c in all_("creator")))[:5],
        publisher=_clean_publisher(all_("publisher")[0]) if all_("publisher") else None,
        published_date=(all_("date") or [None])[0],
        isbn_13=next((i for i in isbns if len(i) == 13), None),
        isbn_10=next((i for i in isbns if len(i) == 10), None),
        page_count=int(pages) if pages else None,
        categories=all_("subject")[:6],
        language=SHORT.get(lang, lang),
        cover_url=COVER.format(ark=f"ark:/12148/{ark}"),
        thumbnail_url=COVER.format(ark=f"ark:/12148/{ark}"),
        sources=["bnf"],
        links={"bnf": url},
    )


async def search(
    client: httpx.AsyncClient, q: str, isbn: str | None, lang: str | None,
    page: int, limit: int,
) -> list[Book]:
    if isbn:
        cql = f'bib.isbn all "{isbn}"'
    else:
        t = _cql_escape(q)
        cql = f'(bib.title all "{t}" or bib.author all "{t}") and bib.doctype any "a"'
        if lang in LANGS:
            cql += f' and bib.language any "{LANGS[lang]}"'
    params = {
        "version": "1.2",
        "operation": "searchRetrieve",
        "query": cql,
        "recordSchema": "dublincore",
        "maximumRecords": limit,
        "startRecord": (page - 1) * limit + 1,
    }
    resp = await client.get(API, params=params)
    resp.raise_for_status()
    root = ET.fromstring(resp.content)
    return [b for r in root.iter(SRW + "recordData") if (b := parse_record(r))]
