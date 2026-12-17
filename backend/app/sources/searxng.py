"""SearXNG (instance privée) : recherche web des versions ebook / livre audio… d'un livre,
selon les types de recherche configurés dans l'administration."""
import asyncio
import re
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel

from ..models import Book
from ..profiles import LinkProfile, render

# Sites de téléchargement illégal : toujours écartés, quel que soit le réglage
BLOCKED = ("libgen", "z-lib", "zlibrary", "1lib.", "annas-archive", "singlelogin", "pdfdrive",
           "oceanofpdf", "epublibre", "ebook-gratuit", "audiobookbay", "tokybook", "goldenaudiobook")


class WebLink(BaseModel):
    title: str
    url: str
    content: str | None = None
    domain: str
    query: int = 0  # index de la requête qui l'a trouvé
    preferred: bool = False
    duration: int | None = None  # minutes, si connue
    thumbnail: str | None = None  # vignette (vidéos)


class QueryRun(BaseModel):
    query: str
    count: int | None = None  # None : non exécutée (mode « fallback »)
    error: str | None = None


class WebLinks(BaseModel):
    kind: str
    label: str
    queries: list[QueryRun]
    results: list[WebLink]
    too_short: int = 0  # résultats masqués par la durée minimale


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def _matches(host: str, domains: list[str]) -> int | None:
    """Index du premier domaine correspondant (sous-domaines compris), sinon None."""
    for i, d in enumerate(domains):
        if host == d or host.endswith("." + d):
            return i
    return None


# Durées écrites dans les pages : « 12 h 03 min », « Durée : 5 heures et 2 minutes »,
# « 10 hrs and 5 mins », « 45 min », « Durée : 7:32:00 »
_HM = re.compile(r"\b(\d{1,3})\s*(?:h|hrs?|heures?|hours?)\.?\s*(?:et|and|,)?\s*(\d{1,2})\s*(?:mi?n|minutes?|mins?)?\b", re.I)
_H = re.compile(r"\b(\d{1,3})\s*(?:heures?|hours?|hrs?)\b", re.I)
_M = re.compile(r"\b(\d{1,4})\s*(?:mi?n|minutes?|mins?)\b", re.I)
_CLOCK = re.compile(r"(?:dur[ée]e|duration|length|longueur)\s*:?\s*(\d{1,3}):(\d{2})(?::(\d{2}))?", re.I)


def _clock(value: str) -> int | None:
    """« 1:02:03 » / « 12:34 » (h:m:s ou m:s) → minutes."""
    parts = [int(p) for p in value.strip().split(":") if p.isdigit()]
    if len(parts) == 3:
        return parts[0] * 60 + parts[1] + round(parts[2] / 60)
    if len(parts) == 2:
        return parts[0] + round(parts[1] / 60)
    return None


def duration(result: dict) -> int | None:
    """Durée en minutes d'un résultat SearXNG : champ « length » des vidéos, sinon le texte."""
    length = result.get("length")
    if isinstance(length, (int, float)) and length > 0:
        return round(length / 60)
    if isinstance(length, str) and length.strip():
        iso = re.fullmatch(r"P?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", length.strip(), re.I)
        if ":" in length:
            if (m := _clock(length)) is not None:
                return m
        elif iso and any(iso.groups()):
            h, m, s = (int(g or 0) for g in iso.groups())
            return h * 60 + m + round(s / 60)
    text = f"{result.get('title') or ''} {result.get('content') or ''}"
    if m := _CLOCK.search(text):
        return int(m[1]) * 60 + int(m[2])  # durée d'un livre audio : h:mm
    if m := _HM.search(text):
        return int(m[1]) * 60 + int(m[2])
    if m := _H.search(text):
        return int(m[1]) * 60
    if m := _M.search(text):
        return int(m[1])
    return None


def too_short(minutes: int | None, profile: LinkProfile) -> bool:
    if not profile.min_duration:
        return False
    return minutes < profile.min_duration if minutes is not None else profile.require_duration


def blocked(url: str) -> bool:
    host = _host(url)
    return any(b in host for b in BLOCKED)


def allowed(url: str, profile: LinkProfile) -> bool:
    """Site accepté : ni pirate, ni exclu, et dans les sites autorisés s'il y en a."""
    host = _host(url)
    if blocked(url) or _matches(host, profile.exclude_domains) is not None:
        return False
    return not profile.only_domains or _matches(host, profile.only_domains) is not None


async def _search(client: httpx.AsyncClient, base_url: str, query: str, profile: LinkProfile,
                  lang: str) -> list[dict]:
    params = {"q": query, "format": "json", "categories": profile.categories or "general"}
    language = lang if profile.language == "auto" else profile.language
    if language:
        params["language"] = language
    if profile.engines.strip():
        params["engines"] = profile.engines.strip()
    resp = await client.get(f"{base_url.rstrip('/')}/search", params=params)
    resp.raise_for_status()
    return resp.json().get("results", [])


async def run_profile(client: httpx.AsyncClient, base_url: str, book: Book, profile: LinkProfile,
                      lang: str) -> WebLinks:
    queries = [render(t, book) for t in profile.queries]
    runs = [QueryRun(query=q) for q in queries]
    raw: list[tuple[int, dict]] = []

    if profile.mode == "all":
        answers = await asyncio.gather(*(_search(client, base_url, q, profile, lang) for q in queries),
                                       return_exceptions=True)
        for i, ans in enumerate(answers):
            if isinstance(ans, BaseException):
                runs[i].error = type(ans).__name__
            else:
                runs[i].count = len(ans)
                raw += [(i, r) for r in ans]
    else:  # fallback : requête suivante seulement si la précédente ne donne rien d'utilisable
        for i, q in enumerate(queries):
            try:
                ans = await _search(client, base_url, q, profile, lang)
            except httpx.HTTPError as exc:
                runs[i].error = type(exc).__name__
                continue
            runs[i].count = len(ans)
            raw += [(i, r) for r in ans]
            if any(r.get("url") and allowed(r["url"], profile)
                   and not too_short(duration(r), profile) for r in ans):
                break

    executed = [r for r in runs if r.count is not None or r.error]
    if executed and all(r.error for r in executed):
        raise httpx.HTTPError("SearXNG indisponible")

    out, seen, short = [], set(), 0
    for i, r in raw:  # requêtes dans l'ordre, puis rang SearXNG
        url = r.get("url")
        if not url or url in seen or not allowed(url, profile):
            continue
        host = _host(url)
        seen.add(url)
        minutes = duration(r)
        if too_short(minutes, profile):
            short += 1
            continue
        thumb = r.get("thumbnail") or r.get("img_src") or None
        if not (isinstance(thumb, str) and thumb.startswith(("https://", "http://"))):
            thumb = None
        out.append(WebLink(title=r.get("title") or url, url=url, content=r.get("content") or None,
                           domain=host, query=i, duration=minutes, thumbnail=thumb,
                           preferred=_matches(host, profile.prefer_domains) is not None))
    # sites préférés d'abord (dans l'ordre de la liste), le reste dans l'ordre trouvé
    rank = {id(x): _matches(x.domain, profile.prefer_domains) for x in out}
    out.sort(key=lambda x: rank[id(x)] if rank[id(x)] is not None else len(profile.prefer_domains))
    return WebLinks(kind=profile.key, label=profile.label, queries=runs, results=out[: profile.max_results], too_short=short)
