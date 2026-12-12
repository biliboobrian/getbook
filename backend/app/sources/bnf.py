"""Catalogue général de la BnF (API SRU, Dublin Core) : dépôt légal, très complet
pour les livres publiés en France, y compris les nouveautés."""
import asyncio
import logging
import re
import time
import xml.etree.ElementTree as ET

import httpx

from ..fuzzy import prefix, significant
from ..models import Book
from ..utils import normalize_isbn

log = logging.getLogger("getbook.bnf")

API = "https://catalogue.bnf.fr/api/SRU"
# Ménagement du serveur de la BnF, qui bloque temporairement les clients trop insistants
MIN_INTERVAL = 0.5  # secondes minimum entre deux requêtes
PAUSE_AFTER_FAILURE = 300  # secondes sans appeler la BnF après un refus de connexion


class BnfPaused(Exception):
    """La BnF a refusé des connexions récemment : on ne l'appelle pas pour l'instant."""


class _Throttle:
    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.last_call = 0.0
        self.paused_until = 0.0

    def check(self) -> None:
        if time.monotonic() < self.paused_until:
            raise BnfPaused("BnF en pause après des refus de connexion")

    def pause(self) -> None:
        self.paused_until = time.monotonic() + PAUSE_AFTER_FAILURE
        log.warning("BnF : refus de connexion, pause de %s s", PAUSE_AFTER_FAILURE)


throttle = _Throttle()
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


async def _query(client: httpx.AsyncClient, cql: str, page: int, limit: int) -> list[Book]:
    throttle.check()
    params = {
        "version": "1.2",
        "operation": "searchRetrieve",
        "query": cql,
        "recordSchema": "dublincore",
        "maximumRecords": limit,
        "startRecord": (page - 1) * limit + 1,
    }
    async with throttle.lock:  # une requête à la fois, espacées
        throttle.check()
        wait = throttle.last_call + MIN_INTERVAL - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        try:
            resp = await client.get(API, params=params)
        except (httpx.ConnectError, httpx.ReadError, httpx.ConnectTimeout) as exc:
            throttle.pause()
            raise exc
        finally:
            throttle.last_call = time.monotonic()
    if resp.status_code in (429, 503):
        throttle.pause()
    resp.raise_for_status()
    root = ET.fromstring(resp.content)
    return [b for r in root.iter(SRW + "recordData") if (b := parse_record(r))]


def tolerant_cql(q: str) -> str | None:
    """Chaque mot significatif, tronqué (évadée* trouve « évadées »), doit apparaître
    dans le titre ou l'auteur : tolère pluriel/singulier et mélange titre + auteur."""
    ws = [prefix(w) for w in significant(q)]
    if not ws:
        return None
    return " and ".join(
        f'(bib.title all "{w}*" or bib.author all "{w}*")' if len(w) >= 3
        else f'(bib.title all "{w}" or bib.author all "{w}")'
        for w in ws[:8]
    )


async def search(
    client: httpx.AsyncClient, q: str, isbn: str | None, lang: str | None,
    page: int, limit: int,
) -> list[Book]:
    if isbn:
        return await _query(client, f'bib.isbn all "{isbn}"', page, limit)

    t = _cql_escape(q)
    suffix = ' and bib.doctype any "a"'
    if lang in LANGS:
        suffix += f' and bib.language any "{LANGS[lang]}"'
    # 1) requête exacte ; 2) requête tolérante seulement s'il manque des résultats
    #    (pluriel/singulier, titre + auteur mélangés) : une seule requête la plupart du temps.
    books = await _query(client, f'(bib.title all "{t}" or bib.author all "{t}")' + suffix, page, limit)
    tol = tolerant_cql(t)
    if tol and len(books) < limit:
        try:
            more = await _query(client, f"({tol})" + suffix, page, limit)
        except (httpx.HTTPError, BnfPaused) as exc:
            log.warning("BnF, requête tolérante en erreur : %r", exc)
            more = []
        seen = {b.id for b in books}
        books += [b for b in more if b.id not in seen]
    return books
