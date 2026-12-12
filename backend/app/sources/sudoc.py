"""Sudoc (ABES) : catalogue collectif des bibliothèques universitaires françaises.
API SRU ouverte, format UNIMARC. Fournit souvent le résumé (champ 330)."""
import re
import xml.etree.ElementTree as ET

import httpx

from ..fuzzy import prefix, significant
from ..models import Book
from ..utils import Throttle, clean_text, normalize_isbn

API = "https://www.sudoc.abes.fr/cbs/sru/"
throttle = Throttle("Sudoc", min_interval=0.5, pause=300)
LANGS = {"fre": "fr", "eng": "en", "ger": "de", "spa": "es", "ita": "it", "por": "pt"}
_NONSORT = re.compile("[\x88\x89\x98\x9c]")  # marqueurs d'articles ignorés au tri


def _sub(rec: ET.Element, tag: str, code: str) -> list[str]:
    out = []
    for df in rec:
        if df.tag.endswith("datafield") and df.get("tag") == tag:
            out += [_NONSORT.sub("", sf.text).strip() for sf in df
                    if sf.get("code") == code and sf.text and sf.text.strip()]
    return out


def _fields(rec: ET.Element, tag: str) -> list[dict[str, str]]:
    out = []
    for df in rec:
        if df.tag.endswith("datafield") and df.get("tag") == tag:
            out.append({sf.get("code"): _NONSORT.sub("", sf.text or "").strip() for sf in df})
    return out


def parse_record(rec: ET.Element) -> Book | None:
    ppn = next((cf.text for cf in rec if cf.tag.endswith("controlfield") and cf.get("tag") == "001"), None)
    titles = _fields(rec, "200")
    if not ppn or not titles or not titles[0].get("a"):
        return None
    t = titles[0]
    title = t["a"] + (f". {t['h'][0].upper()}{t['h'][1:]}" if t.get("h") else "")

    authors = []
    for tag in ("700", "701"):  # auteur principal, co-auteurs (702 = traducteurs… ignorés)
        for f in _fields(rec, tag):
            name = " ".join(x for x in (f.get("b"), f.get("a")) if x)
            if name and name not in authors:
                authors.append(name)

    pub = _fields(rec, "214") or _fields(rec, "210")
    publisher = date = None
    if pub:
        pubs = [sf.text.strip() for df in rec if df.tag.endswith("datafield") and df.get("tag") in ("214", "210")
                for sf in df if sf.get("code") == "c" and sf.text]
        publisher = " / ".join(dict.fromkeys(_NONSORT.sub("", p) for p in pubs)) or None
        if m := re.search(r"(1[5-9]\d\d|20\d\d)", pub[0].get("d", "")):
            date = m.group(1)

    isbns = [n for raw in _sub(rec, "010", "a") + _sub(rec, "073", "a") if (n := normalize_isbn(raw))]
    pages = next((m.group(1) for f in _sub(rec, "215", "a") if (m := re.search(r"(\d+)\s*(?:p\.|pages)", f))), None)
    lang = (_sub(rec, "101", "a") or [None])[0]
    categories = list(dict.fromkeys(_sub(rec, "606", "a") + _sub(rec, "608", "a")))[:6]
    return Book(
        id=f"sudoc-{ppn}",
        title=title,
        subtitle=t.get("e"),
        authors=authors[:5],
        publisher=publisher,
        published_date=date,
        description=clean_text(" ".join(_sub(rec, "330", "a"))),
        isbn_13=next((i for i in isbns if len(i) == 13), None),
        isbn_10=next((i for i in isbns if len(i) == 10), None),
        page_count=int(pages) if pages else None,
        categories=categories,
        language=LANGS.get(lang, lang),
        sources=["sudoc"],
        links={"sudoc": f"https://www.sudoc.fr/{ppn}"},
    )


def build_query(q: str, isbn: str | None) -> str | None:
    if isbn:
        return f"isb={isbn}"
    ws = [re.sub(r"[^a-z0-9]", "", prefix(w)) for w in significant(q)][:8]
    ws = [w for w in ws if w]
    if not ws:
        return None
    # chaque mot, tronqué, n'importe où dans la notice ; livres uniquement
    return " and ".join(f"tou={w}*" if len(w) >= 3 else f"tou={w}" for w in ws) + " and tdo=b"


async def search(
    client: httpx.AsyncClient, q: str, isbn: str | None, page: int, limit: int,
) -> list[Book]:
    query = build_query(q, isbn)
    if not query:
        return []
    params = {
        "operation": "searchRetrieve",
        "version": "1.1",
        "query": query,
        "recordSchema": "unimarc",
        "maximumRecords": limit,
        "startRecord": (page - 1) * limit + 1,
    }
    resp = await throttle.get(client, API, params=params)
    resp.raise_for_status()
    root = ET.fromstring(resp.content)
    records = [e for e in root.iter() if e.tag.split("}")[-1] == "record"
               and any(c.tag.endswith("datafield") for c in e)]
    return [b for r in records if (b := parse_record(r))]
