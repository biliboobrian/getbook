"""SearXNG (instance privée) : recherche web des versions ebook / livre audio… d'un livre,
selon les types de recherche configurés dans l'administration."""
import asyncio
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


class QueryRun(BaseModel):
    query: str
    count: int | None = None  # None : non exécutée (mode « fallback »)
    error: str | None = None


class WebLinks(BaseModel):
    kind: str
    label: str
    queries: list[QueryRun]
    results: list[WebLink]


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def _matches(host: str, domains: list[str]) -> int | None:
    """Index du premier domaine correspondant (sous-domaines compris), sinon None."""
    for i, d in enumerate(domains):
        if host == d or host.endswith("." + d):
            return i
    return None


def blocked(url: str) -> bool:
    host = _host(url)
    return any(b in host for b in BLOCKED)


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
            usable = [(i, r) for r in ans if r.get("url") and not blocked(r["url"])
                      and _matches(_host(r["url"]), profile.exclude_domains) is None]
            raw += usable
            if usable:
                break

    executed = [r for r in runs if r.count is not None or r.error]
    if executed and all(r.error for r in executed):
        raise httpx.HTTPError("SearXNG indisponible")

    out, seen = [], set()
    for i, r in raw:  # requêtes dans l'ordre, puis rang SearXNG
        url = r.get("url")
        if not url or url in seen or blocked(url):
            continue
        host = _host(url)
        if _matches(host, profile.exclude_domains) is not None:
            continue
        seen.add(url)
        out.append(WebLink(title=r.get("title") or url, url=url, content=r.get("content") or None,
                           domain=host, query=i,
                           preferred=_matches(host, profile.prefer_domains) is not None))
    # sites préférés d'abord (dans l'ordre de la liste), le reste dans l'ordre trouvé
    rank = {id(x): _matches(x.domain, profile.prefer_domains) for x in out}
    out.sort(key=lambda x: rank[id(x)] if rank[id(x)] is not None else len(profile.prefer_domains))
    return WebLinks(kind=profile.key, label=profile.label, queries=runs, results=out[: profile.max_results])
