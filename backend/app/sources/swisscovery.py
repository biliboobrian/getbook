"""swisscovery (SLSP) : réseau des bibliothèques suisses, dont la Suisse romande.
API SRU ouverte, format MARC21."""
import re
import xml.etree.ElementTree as ET

import httpx

from ..fuzzy import prefix, significant
from ..models import Book
from ..utils import Throttle, clean_text, normalize_isbn

API = "https://swisscovery.slsp.ch/view/sru/41SLSP_NETWORK"
MARC = "{http://www.loc.gov/MARC21/slim}"
throttle = Throttle("swisscovery", min_interval=0.5, pause=300)
LANGS = {"fre": "fr", "eng": "en", "ger": "de", "spa": "es", "ita": "it", "por": "pt"}
_NONSORT = re.compile(r"<<|>>|[\x88\x89\x98\x9c]")


def _clean(value: str) -> str:
    return re.sub(r"\s+", " ", _NONSORT.sub("", value)).strip(" /:;,.=")


def _fields(rec: ET.Element, tag: str) -> list[dict[str, list[str]]]:
    out = []
    for df in rec.iter(MARC + "datafield"):
        if df.get("tag") == tag:
            d: dict[str, list[str]] = {}
            for sf in df.iter(MARC + "subfield"):
                if sf.text and sf.text.strip():
                    d.setdefault(sf.get("code"), []).append(sf.text.strip())
            out.append(d)
    return out


def _person(name: str) -> str:
    name = _clean(name)
    if "," in name:
        last, first = (p.strip() for p in name.split(",", 1))
        name = f"{first} {last}".strip()
    return name


def parse_record(rec: ET.Element) -> Book | None:
    control = {cf.get("tag"): cf.text or "" for cf in rec.iter(MARC + "controlfield")}
    t = (_fields(rec, "245") or [{}])[0]
    if not control.get("001") or not t.get("a"):
        return None
    title = _clean(t["a"][0])
    if t.get("n") or t.get("p"):
        title += ". " + _clean(" ".join(t.get("n", []) + t.get("p", [])))

    authors = [_person(f["a"][0]) for f in _fields(rec, "100") if f.get("a")]
    for f in _fields(rec, "700"):  # co-auteurs seulement (pas traducteurs, illustrateurs…)
        if f.get("a") and (not f.get("4") or "aut" in f["4"]):
            authors.append(_person(f["a"][0]))

    pub = _fields(rec, "264") or _fields(rec, "260")
    publisher = date = None
    if pub:
        publisher = " / ".join(dict.fromkeys(_clean(p) for p in pub[0].get("b", []))) or None
        if m := re.search(r"(1[5-9]\d\d|20\d\d)", " ".join(pub[0].get("c", []))):
            date = m.group(1)
    if not date and (m := re.match(r"\d{6}[a-z](\d{4})", control.get("008", ""))):
        date = m.group(1)

    isbns = [n for f in _fields(rec, "020") for raw in f.get("a", []) if (n := normalize_isbn(raw))]
    extent = " ".join(a for f in _fields(rec, "300") for a in f.get("a", []))
    # Notice d'un ensemble de plusieurs volumes (un ISBN par volume) : ne pas la rattacher
    # à l'ISBN d'un seul volume, et le nombre de pages est ambigu.
    multi_volume = len(set(isbns)) > 1 or bool(re.match(r"\s*[2-9]\d* vol", extent))
    if multi_volume:
        isbns = []
    pages = None if multi_volume else next(
        (m.group(1) for m in [re.search(r"(\d+)\s*(?:p\.|pages|S\.)", extent)] if m), None)
    lang = control.get("008", "")[35:38] or None
    subjects = [_clean(a) for tag in ("650", "655") for f in _fields(rec, tag) for a in f.get("a", [])]
    return Book(
        id=f"swiss-{control['001']}",
        title=title,
        subtitle=_clean(t["b"][0]) if t.get("b") else None,
        authors=list(dict.fromkeys(a for a in authors if a))[:5],
        publisher=publisher,
        published_date=date,
        description=clean_text(" ".join(a for f in _fields(rec, "520") for a in f.get("a", []))),
        isbn_13=next((i for i in isbns if len(i) == 13), None),
        isbn_10=next((i for i in isbns if len(i) == 10), None),
        page_count=int(pages) if pages else None,
        categories=list(dict.fromkeys(subjects))[:6],
        language=LANGS.get(lang, lang),
        sources=["swisscovery"],
    )


def build_query(q: str, isbn: str | None) -> str | None:
    if isbn:
        return f'alma.isbn="{isbn}"'
    ws = [re.sub(r"[^a-z0-9]", "", prefix(w)) for w in significant(q)][:8]
    ws = [w + ("*" if len(w) >= 3 else "") for w in ws if w]
    return f'alma.all_for_ui all "{" ".join(ws)}"' if ws else None


async def search(client: httpx.AsyncClient, q: str, isbn: str | None, page: int, limit: int) -> list[Book]:
    query = build_query(q, isbn)
    if not query:
        return []
    resp = await throttle.get(client, API, params={
        "version": "1.2", "operation": "searchRetrieve", "query": query,
        "maximumRecords": limit, "startRecord": (page - 1) * limit + 1,
    })
    resp.raise_for_status()
    root = ET.fromstring(resp.content)
    return [b for r in root.iter(MARC + "record") if (b := parse_record(r))]
