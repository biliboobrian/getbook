import json
import shutil
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main
from app.licenses import DEFAULT_POLICY
from app.main import app
from app.utils import clean_text, isbn10_to_13, looks_like_isbn

GOOGLE = {
    "items": [
        {
            "id": "abc",
            "volumeInfo": {
                "title": "L'Étranger",
                "authors": ["Albert Camus"],
                "publisher": "Gallimard",
                "publishedDate": "1942",
                "description": "<p>Aujourd'hui, maman est morte.</p>",
                "industryIdentifiers": [{"type": "ISBN_13", "identifier": "9782070360024"}],
                "imageLinks": {"thumbnail": "http://books.google.com/x?id=abc&zoom=1&edge=curl"},
                "language": "fr",
            },
        }
    ]
}
BNF_XML = """<?xml version="1.0" encoding="UTF-8"?>
<srw:searchRetrieveResponse xmlns:srw="http://www.loc.gov/zing/srw/">
<srw:records><srw:record><srw:recordData>
<oai_dc:dc xmlns:oai_dc="http://www.openarchives.org/OAI/2.0/oai_dc/" xmlns:dc="http://purl.org/dc/elements/1.1/">
  <dc:identifier>http://catalogue.bnf.fr/ark:/12148/cb48853008g</dc:identifier>
  <dc:title>Les Evadées. partie 1</dc:title>
  <dc:creator>Lévy, Marc (1961-....)</dc:creator>
  <dc:publisher>Robert Laffont / Versilio (Paris)</dc:publisher>
  <dc:date>2026</dc:date>
  <dc:identifier>ISBN 9782221243626</dc:identifier>
  <dc:format>1 volume/387 pages ; 23 cm</dc:format>
  <dc:language>fre</dc:language>
</oai_dc:dc>
</srw:recordData></srw:record></srw:records>
</srw:searchRetrieveResponse>"""

SWISS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<searchRetrieveResponse xmlns="http://www.loc.gov/zing/srw/"><records><record><recordData>
<record xmlns="http://www.loc.gov/MARC21/slim">
  <controlfield tag="001">991173096093705501</controlfield>
  <controlfield tag="008">260909s2026    fr ||||| |||| 000 0 fre d</controlfield>
  <datafield ind1=" " ind2=" " tag="020"><subfield code="a">9782221243626</subfield><subfield code="q">partie 1</subfield></datafield>
  <datafield ind1="1" ind2=" " tag="100"><subfield code="a">Lévy, Marc</subfield><subfield code="4">aut</subfield></datafield>
  <datafield ind1="1" ind2="0" tag="245"><subfield code="a">&lt;&lt;Les&gt;&gt; évadées</subfield><subfield code="b">roman</subfield><subfield code="c">Marc Levy</subfield></datafield>
  <datafield ind1=" " ind2="1" tag="264"><subfield code="a">Paris</subfield><subfield code="b">Robert Laffont</subfield><subfield code="b">Versilio</subfield><subfield code="c">[2026]</subfield></datafield>
  <datafield ind1=" " ind2=" " tag="300"><subfield code="a">387 pages</subfield></datafield>
  <datafield ind1=" " ind2=" " tag="520"><subfield code="a">Un roman sur la liberté.</subfield></datafield>
  <datafield ind1="1" ind2=" " tag="700"><subfield code="a">Dupont, Jean</subfield><subfield code="4">trl</subfield></datafield>
</record>
</recordData></record></records></searchRetrieveResponse>"""

SUDOC_XML = """<?xml version="1.0" encoding="UTF-8"?>
<srw:searchRetrieveResponse xmlns:srw="http://www.loc.gov/zing/srw/">
<srw:records><srw:record><srw:recordData>
<record>
  <controlfield tag="001">299338908</controlfield>
  <datafield tag="010" ind1=" " ind2=" "><subfield code="a">978-2-2212-4362-6</subfield></datafield>
  <datafield tag="101" ind1="0" ind2=" "><subfield code="a">fre</subfield></datafield>
  <datafield tag="200" ind1="1" ind2=" "><subfield code="a">\x98Les \x9cévadées</subfield><subfield code="h">partie 1</subfield><subfield code="e">roman</subfield></datafield>
  <datafield tag="214" ind1=" " ind2="0"><subfield code="a">Paris</subfield><subfield code="c">Robert Laffont</subfield><subfield code="c">Versilio</subfield><subfield code="d">DL 2026</subfield></datafield>
  <datafield tag="215" ind1=" " ind2=" "><subfield code="a">1 volume (387 pages)</subfield></datafield>
  <datafield tag="330" ind1=" " ind2=" "><subfield code="a">Jusqu'où est-on prêt à aller pour défendre notre liberté ?</subfield></datafield>
  <datafield tag="608" ind1=" " ind2=" "><subfield code="a">Roman français</subfield></datafield>
  <datafield tag="700" ind1=" " ind2="1"><subfield code="a">Lévy</subfield><subfield code="b">Marc</subfield></datafield>
</record>
</srw:recordData></srw:record></srw:records>
</srw:searchRetrieveResponse>""".replace("\\x98", "\x98").replace("\\x9c", "\x9c")

OPENLIB = {
    "docs": [
        {   # même livre (même ISBN) : doit être fusionné
            "key": "/works/OL1W", "title": "L'étranger", "author_name": ["Albert Camus"],
            "isbn": ["9782070360024"], "cover_i": 42, "number_of_pages_median": 185,
        },
        {"key": "/works/OL2W", "title": "La Peste", "author_name": ["Albert Camus"]},
    ]
}


def handler_factory(google_status=200, ol_status=200, bnf_status=200, sudoc_status=200, swiss_status=200):
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "www.googleapis.com":
            return httpx.Response(google_status, json=GOOGLE)
        if req.url.host == "catalogue.bnf.fr":
            return httpx.Response(bnf_status, content=BNF_XML.encode())
        if req.url.host == "swisscovery.slsp.ch":
            return httpx.Response(swiss_status, content=b'<searchRetrieveResponse xmlns="http://www.loc.gov/zing/srw/"/>')
        if req.url.host == "www.sudoc.abes.fr":
            return httpx.Response(sudoc_status, content=SUDOC_XML.encode())
        if req.url.path == "/search.json":
            return httpx.Response(ol_status, json=OPENLIB)
        if req.url.path == "/works/OL1W.json":
            return httpx.Response(200, json={"description": {"value": "Un roman."}})
        return httpx.Response(404)
    return handler


@pytest.fixture(autouse=True)
def reset_throttles():
    from app import covers
    from app.sources import bnf, sudoc, swisscovery, wikipedia
    covers._throttles.clear()
    covers._throttles["catalogue.bnf.fr"] = bnf.throttle
    for t in (bnf.throttle, sudoc.throttle, swisscovery.throttle, wikipedia.throttle):
        t.reset()
        t.min_interval = 0
    yield


def sign_in(c: TestClient, login: str = "lecteur", admin: bool = False) -> dict:
    """Crée un compte (lien d'invitation administrateur ou ordinaire) et s'y connecte."""
    accounts = app.state.accounts
    if admin:
        token = "jeton-admin-" + login
        app.state.db.conn.execute("DELETE FROM users")
        assert c.portal.call(accounts.setup, token)
    else:
        from app.auth import User
        token = c.portal.call(accounts.invite, User(id=0, login="x", is_admin=False)).token
    r = c.post("/api/auth/register", json={"token": token, "login": login,
                                           "password": "motdepasse", "password_confirm": "motdepasse"})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture
def client():
    def make(signed_in=True, **kw):
        c = TestClient(app)
        c.__enter__()
        app.state.db.clear()
        app.state.accounts.clear()
        if signed_in:
            sign_in(c)
        app.state.downloads.policy = DEFAULT_POLICY
        app.state.db.conn.execute("DELETE FROM media_probes")
        app.state.db.conn.execute("DELETE FROM downloads")
        app.state.db.conn.execute("DELETE FROM download_chapters")
        app.state.db.conn.execute("DELETE FROM items")
        shutil.rmtree(app.state.downloads.dir, ignore_errors=True)
        shutil.rmtree(app.state.covers.dir, ignore_errors=True)
        app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(handler_factory(**kw)))
        return c
    return make


def test_search_merges_sources(client):
    r = client().get("/api/books", params={"q": "camus"})
    assert r.status_code == 200
    books = r.json()["books"]
    # fusion des sources puis reclassement : les livres de Camus d'abord
    assert [b["title"] for b in books] == ["L'Étranger", "La Peste", "Les Evadées. partie 1"]
    b = books[0]
    assert b["sources"] == ["google_books", "openlibrary"]
    assert b["description"] == "Aujourd'hui, maman est morte."
    assert b["page_count"] == 185  # complété par Open Library
    assert b["thumbnail_url"].startswith("/api/covers/")  # jaquette servie par le cache local
    assert b["openlibrary_work"] == "OL1W"


def test_bnf_record(client):
    books = client().get("/api/books", params={"q": "evadees"}).json()["books"]
    b = next(b for b in books if "bnf" in b["sources"])
    assert b["authors"] == ["Marc Lévy"]
    assert b["publisher"] == "Robert Laffont / Versilio"
    assert b["published_date"] == "2026"
    assert b["isbn_13"] == "9782221243626"
    assert b["page_count"] == 387
    assert b["language"] == "fr"
    assert b["cover_url"].startswith("/api/covers/")
    stored, _ = app.state.db.get_book("9782221243626")  # URL d'origine conservée en base
    assert "cb48853008g" in stored.cover_url


def test_search_partial_failure(client):
    r = client(google_status=503).get("/api/books", params={"q": "camus"})
    assert r.status_code == 200
    assert r.json()["errors"] == ["Google Books indisponible"]
    assert len(r.json()["books"]) == 3  # BnF + Sudoc (même ISBN, fusionnés) + 2 OL - 1 fusion


def test_search_all_sources_down(client):
    r = client(google_status=500, ol_status=500, bnf_status=500, sudoc_status=500, swiss_status=500).get("/api/books", params={"q": "camus"})
    assert r.status_code == 502


def test_description(client):
    r = client().get("/api/openlibrary/works/OL1W/description")
    assert r.json() == {"work": "OL1W", "description": "Un roman."}
    assert client().get("/api/openlibrary/works/bad/description").status_code == 422


def test_utils():
    assert looks_like_isbn("978-2-07-036002-4") == "9782070360024"
    assert looks_like_isbn("207036002X") == "207036002X"
    assert looks_like_isbn("camus") is None
    assert isbn10_to_13("2070360024") == "9782070360024"
    assert clean_text("a<br>b &amp; c") == "a\nb & c"


def test_fuzzy_helpers():
    from app.fuzzy import rerank, score
    from app.models import Book
    from app.sources.bnf import tolerant_cql

    levy = Book(id="1", title="Les Evadées. partie 1", authors=["Marc Lévy"], published_date="2026")
    other = Book(id="2", title="S'évader en Europe", authors=["Victoria X"])
    fritz = Book(id="3", title="Les évadées", authors=["Alexandra Fritz"], published_date="2020")
    envolee = Book(id="4", title="Envolée évadée", authors=["Limousheels"], published_date="2026")
    levadee = Book(id="5", title="L'évadée : suivi de Lettres", authors=["Annie de Pène"], published_date="2026")
    # singulier / pluriel, accents, casse, faute de frappe, titre + auteur mélangés
    for q in ["Les évadée", "les evadees", "LES ÉVADÉES", "les évadéés", "les evadess", "évadées levy"]:
        assert score(levy, q) >= 0.9, q
    # titre principal exact d'abord, puis le plus récent
    assert rerank([other, levadee, envolee, fritz, levy], "les évadée") == [levy, fritz, levadee, envolee, other]
    assert tolerant_cql("Les évadées") == '(bib.title all "evadee*" or bib.author all "evadee*")'


def test_get_book_by_isbn_merges_and_adds_description(client):
    r = client().get("/api/books/9782070360024")
    assert r.status_code == 200
    b = r.json()
    assert b["title"] == "L'Étranger"
    assert b["sources"] == ["google_books", "openlibrary"]
    assert b["page_count"] == 185


def test_get_book_by_openlibrary_id(client):
    r = client().get("/api/books/ol-OL1W")
    assert r.status_code == 200
    b = r.json()
    # enrichi par la recherche ISBN (Google), synopsis présent
    assert "google_books" in b["sources"] and "openlibrary" in b["sources"]
    assert b["description"]


def test_get_book_not_found(client):
    assert client().get("/api/books/bnf-inconnu").status_code == 404


def test_spa_fallback(tmp_path):
    from fastapi import FastAPI
    from app.main import SPAStaticFiles

    (tmp_path / "index.html").write_text("<html>app</html>")
    (tmp_path / "app.js").write_text("js")
    spa = FastAPI()
    spa.mount("/", SPAStaticFiles(directory=tmp_path, html=True))
    with TestClient(spa) as c:
        assert c.get("/livre/9782070360024").text == "<html>app</html>"
        assert c.get("/app.js").text == "js"
        assert c.get("/api/inconnu").status_code == 404


def test_bnf_paused_after_connection_refused(client):
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "catalogue.bnf.fr":
            calls.append(req)
            raise httpx.ConnectError("refusé")
        return handler_factory()(req)

    c = client()
    app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    r1 = c.get("/api/books", params={"q": "camus"}).json()
    assert "BnF indisponible" in r1["errors"]
    app.state.db.clear()
    r2 = c.get("/api/books", params={"q": "peste"}).json()
    assert "BnF temporairement indisponible" in r2["errors"]
    assert len(calls) == 1  # plus aucun appel pendant la pause
    assert r2["books"]  # les autres sources répondent toujours


def test_bnf_tolerant_query_only_when_needed(client):
    bnf_queries = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "catalogue.bnf.fr":
            bnf_queries.append(req.url.params["query"])
        return handler_factory()(req)

    c = client()
    app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    c.get("/api/books", params={"q": "les évadée", "limit": 1})  # 1 résultat exact = limite
    assert len(bnf_queries) == 1
    app.state.db.clear()
    c.get("/api/books", params={"q": "les évadée", "limit": 5})  # moins que la limite
    assert len(bnf_queries) == 3 and "evadee*" in bnf_queries[-1]



def test_sudoc_record_and_merge_with_bnf(client):
    books = client().get("/api/books", params={"q": "evadees"}).json()["books"]
    levy = next(b for b in books if b["isbn_13"] == "9782221243626")
    assert set(levy["sources"]) == {"bnf", "sudoc"}  # même ISBN : une seule fiche
    assert levy["description"].startswith("Jusqu'où")  # résumé Sudoc
    assert "sudoc" in levy["links"]


def test_sudoc_parsing():
    import xml.etree.ElementTree as ET
    from app.sources.sudoc import build_query, parse_record

    rec = next(e for e in ET.fromstring(SUDOC_XML.encode()).iter() if e.tag == "record")
    b = parse_record(rec)
    assert b.title == "Les évadées. Partie 1"
    assert b.subtitle == "roman"
    assert b.authors == ["Marc Lévy"]
    assert b.publisher == "Robert Laffont / Versilio"
    assert b.published_date == "2026"
    assert b.page_count == 387 and b.language == "fr"
    assert build_query("Les évadées levy", None) == "tou=evadee* and tou=levy* and tdo=b"
    assert build_query("x", "9782221243626") == "isb=9782221243626"


def test_cover_candidates_order():
    from app.db import cover_urls
    from app.models import Book

    b = Book(id="x", title="t", isbn_13="9782221243626",
             cover_url="https://catalogue.bnf.fr/couverture?x", thumbnail_url="https://x/thumb.jpg")
    assert cover_urls(b) == [
        "https://catalogue.bnf.fr/couverture?x",
        "https://covers.openlibrary.org/b/isbn/9782221243626-L.jpg?default=false",
        "https://x/thumb.jpg",
        "https://books.google.com/books/content?vid=ISBN9782221243626&printsec=frontcover&img=1&zoom=1",
    ]
    assert cover_urls(Book(id="y", title="t", isbn_13="9790000000001")) == []  # ISMN ignoré
    # sans ISBN : la même œuvre cherchée sur Open Library par titre principal + nom de l'auteur
    assert cover_urls(Book(id="z", title="Le corbeau : poème", authors=["Edgar Allan Poe"])) == [
        "https://openlibrary.org/search.json?title=Le+corbeau&author=poe&limit=5&fields=title%2Cauthor_name%2Ccover_i"]
    assert "author=hugo" in cover_urls(Book(id="v", title="Les Contemplations", authors=["Hugo, Victor"]))[0]
    assert cover_urls(Book(id="w", title="Victor Hugo")) == []  # titre seul : trop ambigu
    assert "title=Ce+tremblement&" in cover_urls(Book(id="u", title='"Ce trembleme[n]t"', authors=["Jean Gaudibert"]))[0]


def test_cover_title_match():
    from app.covers import pick_cover
    docs = [{"title": "Le Corbeau et autres poèmes", "author_name": ["Edgar Allan Poe"], "cover_i": 1},
            {"title": "Le corbeau", "author_name": ["Jean Dupont"], "cover_i": 2},
            {"title": "Le Corbeau", "author_name": ["Edgar Allan Poe"], "cover_i": 3}]
    assert pick_cover(docs, "Le corbeau", "poe") == 3  # même titre ET même auteur
    assert pick_cover(docs[:2], "Le corbeau", "poe") is None  # mieux vaut aucune qu'une fausse
    assert pick_cover([{"title": "Le Corbeau", "author_name": ["Poe"]}], "Le corbeau", "poe") is None  # sans image


def test_cover_by_isbn_uses_edition_record(client):
    """Jaquette Open Library par ISBN : identifiant lu dans la notice de l'édition puis image
    par identifiant (l'accès par ISBN de covers.openlibrary.org est limité et finit refusé)."""
    png = _png()
    seen = []

    def handler(req):
        seen.append(f"{req.url.host}{req.url.path}")
        if req.url.host == "openlibrary.org" and req.url.path == "/isbn/9782070360024.json":
            return httpx.Response(200, json={"covers": [-1, 555]})
        if req.url.host == "covers.openlibrary.org" and req.url.path == "/b/id/555-L.jpg":
            return httpx.Response(200, content=png, headers={"content-type": "image/jpeg"})
        if req.url.host in ("covers.openlibrary.org", "books.google.com"):
            return httpx.Response(404)
        return handler_factory()(req)

    c = client()
    app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    book = next(b for b in c.get("/api/books", params={"q": "camus"}).json()["books"] if b["isbn_13"] == "9782070360024")
    assert c.get(book["cover_url"]).status_code == 200
    assert not any("/b/isbn/" in u for u in seen)


def test_cover_found_by_title_for_book_without_isbn(client):
    from app.models import Book
    png = _png()

    def handler(req):
        if req.url.path == "/search.json" and req.url.params.get("title") == "Le corbeau":
            assert req.url.params["author"] == "poe"
            return httpx.Response(200, json={"docs": [
                {"title": "Le Corbeau", "author_name": ["Edgar Allan Poe"], "cover_i": 99}]})
        if req.url.host == "covers.openlibrary.org" and req.url.path == "/b/id/99-L.jpg":
            return httpx.Response(200, content=png, headers={"content-type": "image/jpeg"})
        return handler_factory()(req)

    c = client()
    app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    from app.covers import localize
    db = app.state.db
    book = Book(id="bnf-x", title="Le corbeau", authors=["Edgar Allan Poe"], sources=["bnf"])
    missing = db.register_covers([book])
    url = localize(book, missing).cover_url
    assert url and c.get(url).status_code == 200


def test_wikipedia_summary():
    import asyncio
    from app.models import Book
    from app.sources import wikipedia

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/w/api.php":
            return httpx.Response(200, json={"query": {"search": [
                {"title": "La Peste (Camus)"}, {"title": "L'Étranger"}]}})
        if req.url.path.endswith("/L'%C3%89tranger") or "tranger" in req.url.path:
            return httpx.Response(200, json={
                "description": "roman d'Albert Camus", "extract": "L'Étranger est un roman d'Albert Camus.",
                "content_urls": {"desktop": {"page": "https://fr.wikipedia.org/wiki/L%27%C3%89tranger"}}})
        return httpx.Response(404)

    book = Book(id="x", title="L'Étranger", authors=["Albert Camus"])
    c = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    text, url = asyncio.run(wikipedia.summary(c, book, "fr"))
    assert text.startswith("L'Étranger est un roman")
    assert url.startswith("https://fr.wikipedia.org/wiki/")
    # article sans rapport (pas un livre / mauvais auteur) : ignoré
    other = Book(id="y", title="L'Étranger", authors=["Inconnu Dupont"])
    assert asyncio.run(wikipedia.summary(c, other, "fr")) is None



# ---------- cache serveur ----------

def counting_handler(counter, **kw):
    base = handler_factory(**kw)

    def handler(req):
        counter.append(req.url.host)
        return base(req)
    return handler


def test_search_served_from_db_cache(client):
    calls = []
    c = client()
    app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(counting_handler(calls)))
    first = c.get("/api/books", params={"q": "Camus"}).json()
    n = len(calls)
    second = c.get("/api/books", params={"q": "  camus "}).json()  # même requête normalisée
    assert len(calls) == n  # aucune source rappelée
    assert first["books"] == second["books"]


def test_stale_cache_used_when_all_sources_down(client):
    import time as _time
    c = client()
    c.get("/api/books", params={"q": "camus"})
    app.state.db.conn.execute("UPDATE searches SET expires_at = ?", (_time.time() - 1,))
    app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(
        handler_factory(google_status=500, ol_status=500, bnf_status=500, sudoc_status=500, swiss_status=500)))
    r = c.get("/api/books", params={"q": "camus"})
    assert r.status_code == 200
    assert "résultats en cache" in r.json()["errors"]
    assert r.json()["books"]


def test_book_page_served_from_db_cache(client):
    calls = []
    c = client()
    app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(counting_handler(calls)))
    first = c.get("/api/books/9782070360024").json()
    n = len(calls)
    assert c.get("/api/books/9782070360024").json() == first
    assert len(calls) == n


def test_db_never_loses_fields():
    from app.models import Book
    db = app.state.db if hasattr(app.state, "db") else None
    with TestClient(app):
        db = app.state.db
        db.clear()
        db.save_books([Book(id="a", title="T", isbn_13="9782221243626", description="Résumé", page_count=387)])
        # nouvelle version plus pauvre (autre source, même ISBN) : rien n'est perdu
        [m] = db.save_books([Book(id="b", title="T", isbn_13="9782221243626", publisher="Laffont")])
        assert m.id == "a" and m.description == "Résumé" and m.page_count == 387 and m.publisher == "Laffont"


def _png(w=400, h=600, color=(200, 30, 30)) -> bytes:
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, "PNG")
    return buf.getvalue()


def test_cover_downloaded_compressed_and_cached(client):
    from PIL import Image
    import io
    from app import covers
    covers._throttles.clear()
    png = _png()
    calls = []

    def handler(req):
        if req.url.host == "books.google.com":
            calls.append(req.url)
            return httpx.Response(200, content=png, headers={"content-type": "image/png"})
        return handler_factory()(req)

    c = client()
    app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    url = c.get("/api/books", params={"q": "camus"}).json()["books"][0]["cover_url"]
    r = c.get(url)
    assert r.status_code == 200 and r.headers["content-type"] == "image/webp"
    assert "immutable" in r.headers["cache-control"]
    img = Image.open(io.BytesIO(r.content))
    assert img.format == "WEBP" and img.size == (400, 600)
    thumb = Image.open(io.BytesIO(c.get(url.replace("-l.webp", "-s.webp")).content))
    assert thumb.size[0] <= 220
    assert len(r.content) < len(png)
    c.get(url)
    assert len(calls) == 1  # téléchargée une seule fois


def test_missing_cover_not_refetched(client):
    from app import covers
    covers._throttles.clear()
    calls = []

    def handler(req):
        if req.url.host == "books.google.com":
            calls.append(1)
            return httpx.Response(404)
        return handler_factory()(req)

    c = client()
    app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    url = c.get("/api/books", params={"q": "camus"}).json()["books"][0]["cover_url"]
    r = c.get(url)
    assert r.status_code == 404 and r.headers["cache-control"] == "no-store"  # pas gardée par le navigateur
    n = len(calls)  # une tentative par URL candidate (grande, vignette)
    assert c.get(url).status_code == 404
    assert len(calls) == n  # pas de nouvel essai avant le délai
    assert c.get("/api/covers/" + "0" * 24 + "-l.webp").status_code == 404  # inconnue
    # la fiche ne pointe plus vers une jaquette connue comme introuvable
    first = c.get("/api/books", params={"q": "camus"}).json()["books"][0]
    assert first["cover_url"] is None and first["thumbnail_url"] is None


def test_cover_kept_after_temporary_failure(client):
    """Source momentanément indisponible : la fiche garde l'adresse de la jaquette,
    l'app la redemande et l'obtient dès que la source répond de nouveau."""
    from app import covers
    covers._throttles.clear()
    png = _png()
    state = {"down": True}

    def handler(req):
        if req.url.host in ("books.google.com", "covers.openlibrary.org", "openlibrary.org") and req.url.path != "/search.json":
            if state["down"]:
                return httpx.Response(503)
            if req.url.host == "books.google.com":
                return httpx.Response(200, content=png, headers={"content-type": "image/png"})
            return httpx.Response(404)
        return handler_factory()(req)

    c = client()
    app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    url = c.get("/api/books", params={"q": "camus"}).json()["books"][0]["cover_url"]
    assert c.get(url).status_code == 404
    again = c.get("/api/books", params={"q": "camus"}).json()["books"][0]
    assert again["cover_url"] == url  # toujours proposée (nouvel essai sous peu)
    state["down"] = False
    covers._throttles.clear()  # fin de la pause de la source
    app.state.db.conn.execute("UPDATE covers SET retry_at = 0")  # délai de nouvel essai écoulé
    assert c.get(url).status_code == 200


def test_stats(client):
    c = client()
    c.get("/api/books", params={"q": "camus"})
    s = c.get("/api/stats").json()
    assert s["books"] >= 2 and s["searches"] == 1



def test_swisscovery_parsing():
    import xml.etree.ElementTree as ET
    from app.sources.swisscovery import MARC, build_query, parse_record

    rec = next(ET.fromstring(SWISS_XML.encode()).iter(MARC + "record"))
    b = parse_record(rec)
    assert b.title == "Les évadées" and b.subtitle == "roman"
    assert b.authors == ["Marc Lévy"]  # traducteur (trl) ignoré
    assert b.publisher == "Robert Laffont / Versilio"
    assert b.published_date == "2026" and b.page_count == 387 and b.language == "fr"
    assert b.isbn_13 == "9782221243626" and b.description == "Un roman sur la liberté."
    assert build_query("Les évadées levy", None) == 'alma.all_for_ui all "evadee* levy*"'


def test_google_placeholder_skipped_for_next_candidate(client):
    import hashlib
    from app import covers
    placeholder = b"placeholder-bytes"
    covers.PLACEHOLDERS.add(hashlib.md5(placeholder).hexdigest())
    png = _png(300, 450)
    hosts = []

    def handler(req):
        if req.url.host == "books.google.com" and "zoom=1" in str(req.url) and "vid=ISBN" in str(req.url):
            hosts.append("google-isbn")
            return httpx.Response(200, content=placeholder, headers={"content-type": "image/png"})
        if req.url.host == "books.google.com":  # jaquette de la source (API) : 404
            return httpx.Response(404)
        if req.url.host == "openlibrary.org" and req.url.path.startswith("/isbn/"):
            return httpx.Response(200, json={"covers": [7]})
        if req.url.host == "covers.openlibrary.org":
            hosts.append("openlibrary")
            return httpx.Response(200, content=png, headers={"content-type": "image/jpeg"})
        return handler_factory()(req)

    c = client()
    app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    peste = next(b for b in c.get("/api/books", params={"q": "camus"}).json()["books"]
                 if b["title"] == "L'Étranger")
    r = c.get(peste["cover_url"])
    assert r.status_code == 200 and r.headers["content-type"] == "image/webp"
    assert "openlibrary" in hosts  # image par défaut Google rejetée, candidate suivante


def test_cached_search_covers_still_served_after_provider_change(client):
    png = _png()

    def handler(req):
        if req.url.host == "books.google.com":
            return httpx.Response(200, content=png, headers={"content-type": "image/png"})
        return handler_factory()(req)

    c = client()
    app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    c.get("/api/books", params={"q": "camus"})
    app.state.db.conn.execute("DELETE FROM covers")  # ex. jaquettes enregistrées avec d'anciennes règles
    url = c.get("/api/books", params={"q": "camus"}).json()["books"][0]["cover_url"]  # depuis le cache
    assert c.get(url).status_code == 200



def test_flat_generic_image_rejected():
    from app.covers import compress
    assert compress(_png(400, 600, (150, 155, 160))) is None  # gris uniforme : visuel générique
    import io
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (400, 600), (240, 235, 225))
    ImageDraw.Draw(im).rectangle((50, 200, 350, 500), fill=(180, 20, 20))  # vraie couverture
    buf = io.BytesIO(); im.save(buf, "PNG")
    assert compress(buf.getvalue()) is not None


# ---------- liens ebook / livre audio (SearXNG) ----------

SEARX_RESULTS = {"results": [
    {"title": "L'Étranger - ebook (ePub) - Albert Camus - Achat ebook | fnac", "url": "https://www.fnac.com/a1/l-etranger", "content": "Ebook ePub"},
    {"title": "L'Étranger PDF gratuit", "url": "https://libgen.is/book/123", "content": "download"},
    {"title": "L'Étranger - Gallimard", "url": "https://www.gallimard.fr/etranger", "content": None},
    {"title": "doublon", "url": "https://www.fnac.com/a1/l-etranger"},
]}


def searx_client(client, monkeypatch, answer=lambda q: SEARX_RESULTS, queries=None):
    monkeypatch.setattr(main.settings, "searxng_url", "http://searxng:8080")
    monkeypatch.setattr(main.settings, "admin_password", "secret")
    log = queries if queries is not None else []

    def handler(req):
        if req.url.host == "searxng":
            log.append(dict(req.url.params))
            return httpx.Response(200, json=answer(req.url.params["q"]))
        return handler_factory()(req)

    c = client()
    app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return c


ADMIN = {"Authorization": "Bearer secret"}


def test_default_ebook_profile_runs_all_queries_merged_and_cached(client, monkeypatch):
    calls = []
    c = searx_client(client, monkeypatch, queries=calls)
    body = c.get("/api/books/9782070360024/links/ebook").json()
    assert [q["query"] for q in body["queries"]] == [
        '"L\'Étranger" Albert Camus ebook epub', '"L\'Étranger" Albert Camus ebook']
    assert all(q["count"] == 4 for q in body["queries"])
    # libgen écarté, doublons fusionnés, fnac.com (site préféré) en tête
    assert [x["domain"] for x in body["results"]] == ["fnac.com", "gallimard.fr"]
    assert body["results"][0]["preferred"] is True
    n = len(calls)
    assert c.get("/api/books/9782070360024/links/ebook").json() == body
    assert len(calls) == n  # cache


def test_link_kinds_public_list(client, monkeypatch):
    c = searx_client(client, monkeypatch)
    kinds = c.get("/api/link-kinds").json()
    assert [k["key"] for k in kinds] == ["ebook", "audiobook"]
    monkeypatch.setattr(main.settings, "searxng_url", None)
    assert c.get("/api/link-kinds").json() == []  # pas de boutons sans SearXNG


def test_admin_requires_password(client, monkeypatch):
    c = searx_client(client, monkeypatch)
    assert c.get("/api/admin/profiles").status_code == 401
    assert c.get("/api/admin/profiles", headers={"Authorization": "Bearer faux"}).status_code == 401
    assert c.get("/api/admin/profiles", headers=ADMIN).status_code == 200
    monkeypatch.setattr(main.settings, "admin_password", None)
    assert c.get("/api/admin/profiles", headers=ADMIN).status_code == 403  # compte non administrateur


def test_admin_create_custom_kind_used_by_book_page(client, monkeypatch):
    calls = []
    c = searx_client(client, monkeypatch, queries=calls)
    profile = {
        "key": "bd", "label": "BD numérique", "icon": "💬", "order": 3, "mode": "fallback",
        "queries": ['"{title}" {author} bd numérique', "{title} {isbn} izneo"],
        "language": "fr", "engines": "duckduckgo,bing", "max_results": 1,
        "exclude_domains": ["https://www.gallimard.fr/x"], "prefer_domains": [],
    }
    r = c.put("/api/admin/profiles/bd", json=profile, headers=ADMIN)
    assert r.status_code == 200 and r.json()["exclude_domains"] == ["gallimard.fr"]
    assert "bd" in [k["key"] for k in c.get("/api/link-kinds").json()]
    body = c.get("/api/books/9782070360024/links/bd").json()
    assert len(calls) == 1  # fallback : 1re requête suffisante
    assert calls[0]["engines"] == "duckduckgo,bing" and calls[0]["language"] == "fr"
    assert [x["domain"] for x in body["results"]] == ["fnac.com"]  # max 1, gallimard exclu
    assert body["queries"][1]["count"] is None  # 2e requête non exécutée


def test_fallback_runs_next_query_when_empty(client, monkeypatch):
    calls = []
    c = searx_client(client, monkeypatch, answer=lambda q: {"results": []} if '"' in q else SEARX_RESULTS,
                     queries=calls)
    p = c.get("/api/admin/profiles", headers=ADMIN).json()[1]  # audiobook
    p.update(mode="fallback", queries=['"{title}" {author} livre audio', "{title} {author} audible"])
    c.put("/api/admin/profiles/audiobook", json=p, headers=ADMIN)
    body = c.get("/api/books/9782070360024/links/audiobook").json()
    assert [q["query"] for q in body["queries"]] == ['"L\'Étranger" Albert Camus livre audio',
                                                     "L'Étranger Albert Camus audible"]
    assert len(calls) == 2 and body["results"]


def test_profile_update_invalidates_cache(client, monkeypatch):
    calls = []
    c = searx_client(client, monkeypatch, queries=calls)
    c.get("/api/books/9782070360024/links/ebook")
    n = len(calls)
    p = c.get("/api/admin/profiles", headers=ADMIN).json()[0]
    p["queries"] = ['"{title}" {author} epub']
    c.put("/api/admin/profiles/ebook", json=p, headers=ADMIN)
    body = c.get("/api/books/9782070360024/links/ebook").json()
    assert len(calls) == n + 1 and body["queries"][0]["query"].endswith("epub")


def test_profile_validation(client, monkeypatch):
    c = searx_client(client, monkeypatch)
    base = {"key": "x", "label": "X", "queries": ["{title}"]}
    assert c.put("/api/admin/profiles/x", json={**base, "queries": ["{titre} ebook"]}, headers=ADMIN).status_code == 422
    assert c.put("/api/admin/profiles/x", json={**base, "queries": ["   "]}, headers=ADMIN).status_code == 422
    assert c.put("/api/admin/profiles/x", json={**base, "key": "X Y"}, headers=ADMIN).status_code == 422
    assert c.put("/api/admin/profiles/y", json=base, headers=ADMIN).status_code == 422  # clé ≠ adresse
    assert c.put("/api/admin/profiles/x", json=base, headers=ADMIN).status_code == 200


def test_admin_delete_and_disabled_kind(client, monkeypatch):
    c = searx_client(client, monkeypatch)
    p = c.get("/api/admin/profiles", headers=ADMIN).json()[1]
    c.put("/api/admin/profiles/audiobook", json={**p, "enabled": False}, headers=ADMIN)
    assert [k["key"] for k in c.get("/api/link-kinds").json()] == ["ebook"]
    assert c.get("/api/books/9782070360024/links/audiobook").status_code == 404
    assert c.delete("/api/admin/profiles/ebook", headers=ADMIN).status_code == 204
    assert c.delete("/api/admin/profiles/ebook", headers=ADMIN).status_code == 404
    assert c.get("/api/link-kinds").json() == []


def test_admin_test_unsaved_profile(client, monkeypatch):
    calls = []
    c = searx_client(client, monkeypatch, queries=calls)
    draft = {"key": "essai", "label": "Essai", "queries": ["{title} {publisher} {year} {isbn}"]}
    r = c.post("/api/admin/test", json={"book_id": "9782070360024", "profile": draft}, headers=ADMIN)
    assert r.status_code == 200
    body = r.json()
    assert body["book"]["title"] == "L'Étranger"
    assert body["links"]["queries"][0]["query"] == "L'Étranger Gallimard 1942 9782070360024"
    assert c.get("/api/admin/profiles", headers=ADMIN).json()[-1]["key"] != "essai"  # non enregistré
    # un titre / auteur au lieu d'un identifiant : 1er livre trouvé
    r = c.post("/api/admin/test", json={"book_id": "camus étranger", "profile": draft}, headers=ADMIN)
    assert r.status_code == 200 and r.json()["book"]["title"] == "L'Étranger"


def test_render_placeholders():
    from app.models import Book
    from app.profiles import render
    b = Book(id="x", title="Les Evadées. partie 1", authors=["Marc Lévy"], published_date="2026-03")
    assert render('"{title}" {author} {year} {publisher}', b) == '"Les Evadées" Marc Lévy 2026'
    assert render('"{publisher}" {title}', b) == "Les Evadées"  # variable vide entre guillemets


def test_links_without_searxng(client, monkeypatch):
    monkeypatch.setattr(main.settings, "searxng_url", None)
    assert client().get("/api/books/9782070360024/links/ebook").status_code == 503


def test_swisscovery_multi_volume_record_not_attached_to_one_isbn():
    import xml.etree.ElementTree as ET
    from app.sources.swisscovery import MARC, parse_record

    xml = SWISS_XML.replace(
        '<subfield code="q">partie 1</subfield></datafield>',
        '<subfield code="q">partie 1</subfield></datafield><datafield ind1=" " ind2=" " tag="020">'
        '<subfield code="a">9782221281765</subfield><subfield code="q">partie 2</subfield></datafield>',
    ).replace("387 pages", "2 volumes (387 ; 368 pages)")
    b = parse_record(next(ET.fromstring(xml.encode()).iter(MARC + "record")))
    assert b.isbn_13 is None and b.page_count is None


def test_book_page_prefers_fresh_source_data(client):
    from app.models import Book
    c = client()
    # fiche en cache erronée (ex. ancienne règle de fusion)
    app.state.db.save_books([Book(id="old", title="Mauvais titre", isbn_13="9782070360024", page_count=1)])
    b = c.get("/api/books/9782070360024").json()
    assert b["title"] == "L'Étranger" and b["page_count"] == 185


def test_duration_parsing():
    from app.sources.searxng import duration
    assert duration({"length": "1:02:40"}) == 63
    assert duration({"length": "3:20"}) == 3
    assert duration({"length": 5400}) == 90
    assert duration({"length": "PT2H5M"}) == 125
    assert duration({"title": "Les Évadées", "content": "Durée : 12 h 03 min. Lu par…"}) == 723
    assert duration({"content": "Length: 10 hrs and 5 mins"}) == 605
    assert duration({"content": "Durée : 7:32:00"}) == 452
    assert duration({"content": "Extrait de 4 minutes"}) == 4
    assert duration({"content": "Écoutez 9 heures de lecture"}) == 540
    assert duration({"title": "Les Évadées - Fnac", "content": "Livre audio CD"}) is None


def test_min_duration_hides_short_results(client, monkeypatch):
    results = {"results": [
        {"title": "Les Évadées - extrait", "url": "https://www.youtube.com/watch?v=a", "length": "4:12"},
        {"title": "Les Évadées livre audio", "url": "https://www.audible.fr/x", "content": "Durée : 11 h et 2 min"},
        {"title": "Les Évadées - Fnac", "url": "https://www.fnac.com/y", "content": "CD audio"},
    ]}
    c = searx_client(client, monkeypatch, answer=lambda q: results)
    p = c.get("/api/admin/profiles", headers=ADMIN).json()[1]  # audiobook
    p.update(queries=["{title} livre audio"], min_duration=60)
    c.put("/api/admin/profiles/audiobook", json=p, headers=ADMIN)
    body = c.get("/api/books/9782070360024/links/audiobook").json()
    assert [(x["domain"], x["duration"]) for x in body["results"]] == [("audible.fr", 662), ("fnac.com", None)]
    assert body["too_short"] == 1
    p["require_duration"] = True  # durée inconnue : masqué aussi
    c.put("/api/admin/profiles/audiobook", json=p, headers=ADMIN)
    body = c.get("/api/books/9782070360024/links/audiobook").json()
    assert [x["domain"] for x in body["results"]] == ["audible.fr"] and body["too_short"] == 2


def test_only_domains_restricts_results(client, monkeypatch):
    c = searx_client(client, monkeypatch)
    p = c.get("/api/admin/profiles", headers=ADMIN).json()[0]  # ebook
    p["only_domains"] = ["https://www.Gallimard.fr/catalogue", "libgen.is"]
    r = c.put("/api/admin/profiles/ebook", json=p, headers=ADMIN)
    assert r.json()["only_domains"] == ["gallimard.fr", "libgen.is"]
    body = c.get("/api/books/9782070360024/links/ebook").json()
    # fnac écarté (non autorisé), libgen toujours bloqué même s'il est autorisé
    assert [x["domain"] for x in body["results"]] == ["gallimard.fr"]


# ---------- téléchargement des liens sous licence libre (yt-dlp simulé) ----------

def fake_ytdlp(monkeypatch, meta: dict, files: dict[str, bytes] | None = None):
    from app import downloads
    probes = []

    def probe(url, cache_dir):
        probes.append(url)
        return {"title": "Titre", "license": None, "uploader": "Chaîne", "playlist": False,
                "extractor": "Youtube"} | meta

    def fetch(url, target, cache_dir, max_bytes, on_progress, cancel=None):
        on_progress(0.5)
        on_progress(0.5, "convert")
        for name, data in (files or {"Titre.m4a": b"audio" * 100}).items():
            (target / name).write_bytes(data)

    monkeypatch.setattr(downloads, "probe", probe)
    monkeypatch.setattr(downloads, "fetch", fetch)
    return probes


def wait_done(c, jid):
    for _ in range(100):
        job = c.get(f"/api/downloads/{jid}").json()
        if job["status"] in ("done", "error"):
            return job
        time.sleep(0.05)
    raise AssertionError("téléchargement jamais terminé")


def test_license_rules():
    from app.downloads import is_media_url
    from app.licenses import detect
    assert detect("Creative Commons Attribution license (reuse allowed)") == "cc-by"
    assert detect("http://creativecommons.org/publicdomain/mark/1.0/") == "pd"
    assert detect("https://creativecommons.org/publicdomain/zero/1.0/") == "cc0"
    assert detect("https://creativecommons.org/licenses/by-nc-sa/3.0/") == "cc-by-nc-sa"
    assert detect("by-nd") == "cc-by-nd" and detect("cc-by-nc") == "cc-by-nc"
    assert detect("no-rights-reserved") == "pd" and detect("Licence Art Libre 1.3") == "lal"
    for text in (None, "", "all-rights-reserved", "Standard YouTube License", "Copyright Creative Commons"):
        assert detect(text) is None
    from app.licenses import LicensePolicy
    strict = LicensePolicy(rules=[], require_license=True)
    allowed, reason = strict.verdict("cc-by-nc")
    assert allowed and reason is None
    assert strict.verdict(None) == (False, "licence non indiquée par la source")
    assert DEFAULT_POLICY.verdict(None) == (True, None)  # aucune restriction par défaut
    assert is_media_url("https://m.youtube.com/watch?v=x") and is_media_url("https://archive.org/details/x")
    assert not is_media_url("https://www.fnac.com/a1") and not is_media_url("file:///etc/passwd")
    assert not is_media_url("https://youtube.com.evil.example/x")


def test_download_without_declared_license(client, monkeypatch):
    """Pas de licence déclarée : le bouton reste proposé (aucune restriction par défaut)."""
    c = client()
    probes = fake_ytdlp(monkeypatch, {"license": None})
    url = "https://www.youtube.com/watch?v=nonlibre"
    check = c.get("/api/media/check", params={"url": url}).json()
    assert check["allowed"] is True and check["reason"] is None
    assert check["license"] is None and check["license_key"] is None
    job = c.post("/api/downloads", json={"url": url}).json()
    assert wait_done(c, job["id"])["status"] == "done"
    c.get("/api/media/check", params={"url": url})
    assert len(probes) == 1  # contrôle en cache
    # autre site : refusé sans même interroger yt-dlp
    assert c.get("/api/media/check", params={"url": "https://www.fnac.com/x"}).json()["allowed"] is False
    assert c.post("/api/downloads", json={"url": "https://www.fnac.com/x"}).status_code == 422
    assert len(probes) == 1


def test_download_restricted_to_free_licenses(client, monkeypatch):
    """Réglage d'administration : le bouton peut être limité aux licences acceptées."""
    c = client()
    monkeypatch.setattr(main.settings, "admin_password", "secret")
    fake_ytdlp(monkeypatch, {"license": "Standard YouTube License"})
    url = "https://www.youtube.com/watch?v=standard"
    assert c.get("/api/media/check", params={"url": url}).json()["allowed"] is True
    data = c.put("/api/admin/licenses", headers=ADMIN, json={"rules": [], "require_license": True}).json()
    assert data["require_license"] is True
    check = c.get("/api/media/check", params={"url": url}).json()
    assert check["allowed"] is False and "licence" in check["reason"]
    # la licence déclarée reste affichée (aucune licence libre reconnue)
    assert check["license"] == "Standard YouTube License" and check["license_key"] is None
    assert c.post("/api/downloads", json={"url": url}).status_code == 403


def test_download_creative_commons(client, monkeypatch):
    c = client()
    fake_ytdlp(monkeypatch, {"license": "Creative Commons Attribution license (reuse allowed)"})
    url = "https://www.youtube.com/watch?v=libre"
    assert c.get("/api/media/check", params={"url": url}).json()["allowed"] is True
    job = c.post("/api/downloads", json={"url": url}).json()
    done = wait_done(c, job["id"])
    assert done["status"] == "done" and done["filename"] == "Titre.m4a" and done["size"] == 500
    assert done["format"] == "opus" and done["phase"] is None
    r = c.get(f"/api/downloads/{job['id']}/file")
    assert r.status_code == 200 and r.content == b"audio" * 100
    assert "attachment" in r.headers["content-disposition"] and r.headers["content-type"] == "audio/mp4"
    assert c.post("/api/downloads", json={"url": url}).json()["status"] == "done"  # déjà prêt


def test_downloads_run_in_parallel(client, monkeypatch):
    """Plusieurs livres audio se préparent en même temps (DOWNLOADS_CONCURRENT, 3 par défaut),
    les suivants attendent leur tour."""
    import threading
    from app import downloads
    c = client()
    fake_ytdlp(monkeypatch, {"license": None})
    lock, running, peak, release = threading.Lock(), [0], [0], threading.Event()

    def fetch(url, target, cache_dir, max_bytes, on_progress, cancel=None):
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        release.wait(5)
        (target / "Titre.opus").write_bytes(b"audio")
        with lock:
            running[0] -= 1

    monkeypatch.setattr(downloads, "fetch", fetch)
    jobs = [c.post("/api/downloads", json={"url": f"https://www.youtube.com/watch?v=p{i}"}).json()
            for i in range(4)]
    for _ in range(100):
        statuses = [c.get(f"/api/downloads/{j['id']}").json()["status"] for j in jobs]
        if statuses.count("running") == 3:
            break
        time.sleep(0.05)
    assert sorted(statuses) == ["queued", "running", "running", "running"]
    release.set()
    assert all(wait_done(c, j["id"])["status"] == "done" for j in jobs)
    assert peak[0] == 3


def log_in(c, login):
    c.cookies.clear()
    assert c.post("/api/auth/login", json={"login": login, "password": "motdepasse"}).status_code == 200


def blocking_fetch(monkeypatch):
    """yt-dlp simulé qui ne finit que si on l'interrompt (ou après 5 s)."""
    from app import downloads

    def fetch(url, target, cache_dir, max_bytes, on_progress, cancel=None):
        on_progress(0.1)
        if cancel.wait(5):
            (target / "partiel.part").write_bytes(b"x")
            raise RuntimeError("DownloadCancelled")
        (target / "Titre.opus").write_bytes(b"audio")

    monkeypatch.setattr(downloads, "fetch", fetch)


def test_download_cancelled_by_requester_or_admin(client, monkeypatch):
    """Chaque compte interrompt ses propres demandes (en attente ou en cours) ; une préparation
    attendue par d'autres comptes continue pour eux ; un administrateur peut tout arrêter."""
    import asyncio
    c = client(signed_in=False)
    sign_in(c, "chef", admin=True)
    sign_in(c, "anne")
    sign_in(c, "bob")
    fake_ytdlp(monkeypatch, {"license": None})
    blocking_fetch(monkeypatch)
    downloader = c.app.state.downloads
    downloader.slots = asyncio.Semaphore(1)
    url = lambda v: f"https://www.youtube.com/watch?v={v}"  # noqa: E731
    log_in(c, "anne")
    v1 = c.post("/api/downloads", json={"url": url("c1")}).json()
    v2 = c.post("/api/downloads", json={"url": url("c2")}).json()
    assert v1["mine"] and v1["can_cancel"] and v1["requesters"] == []
    for _ in range(100):
        if c.get(f"/api/downloads/{v1['id']}").json()["status"] == "running":
            break
        time.sleep(0.02)
    assert c.get(f"/api/downloads/{v2['id']}").json()["status"] == "queued"
    log_in(c, "bob")
    seen = {j["id"]: j for j in c.get("/api/downloads").json()}
    assert not seen[v1["id"]]["can_cancel"] and not seen[v1["id"]]["mine"]
    assert c.post(f"/api/downloads/{v1['id']}/cancel").status_code == 403
    assert c.post("/api/downloads", json={"url": url("c2")}).json()["mine"]  # bob l'attend aussi
    # anne retire sa demande : bob l'attend encore, elle reste dans la file
    log_in(c, "anne")
    assert c.post(f"/api/downloads/{v2['id']}/cancel").json() == {"cancelled": False}
    job = c.get(f"/api/downloads/{v2['id']}").json()
    assert job["status"] == "queued" and not job["mine"] and not job["can_cancel"]
    # en cours de téléchargement : arrêté, rien ne reste
    assert c.post(f"/api/downloads/{v1['id']}/cancel").json() == {"cancelled": True}
    assert c.get(f"/api/downloads/{v1['id']}").status_code == 404
    assert not (downloader.dir / v1["id"]).exists()
    assert c.post(f"/api/downloads/{v1['id']}/cancel").status_code == 404
    # l'administrateur voit qui attend et arrête la préparation de bob
    log_in(c, "chef")
    job = c.get(f"/api/downloads/{v2['id']}").json()
    assert job["can_cancel"] and not job["mine"] and [r["login"] for r in job["requesters"]] == ["bob"]
    assert c.post(f"/api/downloads/{v2['id']}/cancel").json() == {"cancelled": True}
    assert c.get(f"/api/downloads/{v2['id']}").status_code == 404
    assert [j for j in c.get("/api/downloads").json() if j["status"] in ("queued", "running")] == []


def test_cancelled_redo_keeps_previous_file(client, monkeypatch):
    """Annuler la nouvelle préparation d'un fichier d'ancien format, encore en attente, rend l'ancien."""
    import asyncio
    from app.downloads import job_id
    c = client()
    fake_ytdlp(monkeypatch, {"license": None})
    blocking_fetch(monkeypatch)
    downloader = c.app.state.downloads
    downloader.slots = asyncio.Semaphore(1)
    url = "https://www.youtube.com/watch?v=ancien"
    jid = job_id(url)
    (downloader.dir / jid).mkdir(parents=True)
    (downloader.dir / jid / "Titre.mp3").write_bytes(b"old")
    old = {"id": jid, "url": url, "status": "done", "filename": "Titre.mp3", "size": 3, "format": "mp3"}
    downloader.db.conn.execute("INSERT INTO downloads (id, data, accessed_at) VALUES (?, ?, ?)",
                               (jid, json.dumps(old), time.time()))
    busy = c.post("/api/downloads", json={"url": "https://www.youtube.com/watch?v=occupe"}).json()
    assert c.post("/api/downloads", json={"url": url}).json()["status"] == "queued"
    assert c.post(f"/api/downloads/{jid}/cancel").json() == {"cancelled": True}
    job = c.get(f"/api/downloads/{jid}").json()
    assert job["status"] == "done" and job["filename"] == "Titre.mp3"
    assert c.get(f"/api/downloads/{jid}/file").content == b"old"
    assert c.post(f"/api/downloads/{busy['id']}/cancel").json() == {"cancelled": True}


def test_download_redone_in_current_format(client, monkeypatch):
    """Un fichier préparé dans un ancien format (ex. MP3) est refait en AAC à la demande suivante."""
    from app.downloads import job_id
    c = client()
    fake_ytdlp(monkeypatch, {"license": "Creative Commons Attribution license (reuse allowed)"})
    url = "https://www.youtube.com/watch?v=ancien"
    jid = job_id(url)
    downloader = c.app.state.downloads
    (downloader.dir / jid).mkdir(parents=True)
    (downloader.dir / jid / "Titre.mp3").write_bytes(b"old")
    old = {"id": jid, "url": url, "status": "done", "filename": "Titre.mp3", "size": 3, "format": "mp3"}
    downloader.db.conn.execute("INSERT INTO downloads (id, data, accessed_at) VALUES (?, ?, ?)",
                               (jid, json.dumps(old), time.time()))
    assert c.post("/api/downloads", json={"url": url}).json()["status"] == "queued"
    done = wait_done(c, jid)
    assert done["filename"] == "Titre.m4a" and done["format"] == "opus"
    assert not (downloader.dir / jid / "Titre.mp3").exists()


def test_download_archive_chapters_zipped(client, monkeypatch):
    import io
    import zipfile
    c = client()
    fake_ytdlp(monkeypatch, {"license": "http://creativecommons.org/publicdomain/mark/1.0/", "playlist": True,
                             "extractor": "ArchiveOrg", "title": "Les Misérables"},
               files={"001 - Chapitre 1.mp3": b"a", "002 - Chapitre 2.mp3": b"b"})
    job = c.post("/api/downloads", json={"url": "https://archive.org/details/miserables_librivox"}).json()
    done = wait_done(c, job["id"])
    assert done["filename"] == "Les Misérables.zip"
    z = zipfile.ZipFile(io.BytesIO(c.get(f"/api/downloads/{job['id']}/file").content))
    assert z.namelist() == ["001 - Chapitre 1.mp3", "002 - Chapitre 2.mp3"]


def test_download_tracks_playable(client, monkeypatch):
    """Chaque chapitre de l'archive s'écoute dans l'app, avec avance rapide (Range)."""
    c = client()
    fake_ytdlp(monkeypatch, {"license": "http://creativecommons.org/publicdomain/mark/1.0/", "playlist": True,
                             "extractor": "ArchiveOrg", "title": "Livre"},
               files={"001 - Un.mp3": b"0123456789", "002 - Deux.mp3": b"abcdefghij" * 3})
    job = c.post("/api/downloads", json={"url": "https://archive.org/details/livre_librivox"}).json()
    wait_done(c, job["id"])
    base = f"/api/downloads/{job['id']}/tracks"
    assert c.get(base).json() == [{"index": 0, "name": "001 - Un.mp3", "size": 10},
                                  {"index": 1, "name": "002 - Deux.mp3", "size": 30}]
    r = c.get(f"{base}/1")
    assert r.status_code == 200 and r.content == b"abcdefghij" * 3 and r.headers["content-type"] == "audio/mpeg"
    r = c.get(f"{base}/1", headers={"Range": "bytes=5-9"})
    assert r.status_code == 206 and r.content == b"fghij" and r.headers["content-range"] == "bytes 5-9/30"
    r = c.get(f"{base}/0", headers={"Range": "bytes=-3"})
    assert r.status_code == 206 and r.content == b"789"
    assert c.get(f"{base}/0", headers={"Range": "bytes=50-"}).status_code == 416
    assert c.get(f"{base}/2").status_code == 404
    assert c.get("/api/downloads/00000000000000000000/tracks").status_code == 404


def test_conversion_progress_watchers_stopped(monkeypatch, tmp_path):
    """yt-dlp signale parfois deux fois le début d'une conversion : un seul suivi par
    fichier, arrêté à la fin (sinon « conversion 33 % » restait affiché pendant les
    chapitres suivants, et le suivi ne s'arrêtait jamais)."""
    import sys
    import threading
    import types
    from app import downloads

    class FakeYDL:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def download(self, urls):
            pp = self.opts["postprocessor_hooks"][0]
            dl = self.opts["progress_hooks"][0]
            for n in (1, 2):
                src = tmp_path / f"{n:03d} - ch.webm"
                info = {"filepath": str(src), "duration": 60, "playlist_index": n, "n_entries": 2}
                dl({"status": "downloading", "downloaded_bytes": 50, "total_bytes": 100, "info_dict": info})
                pp({"postprocessor": "ExtractAudio", "status": "started", "info_dict": info})
                pp({"postprocessor": "ExtractAudio", "status": "started", "info_dict": info})
                src.with_suffix(".m4a").write_bytes(b"x" * 100)
                done = info | {"filepath": str(src.with_suffix(".m4a"))}
                pp({"postprocessor": "ExtractAudio", "status": "finished", "info_dict": done})
                pp({"postprocessor": "ExtractAudio", "status": "finished", "info_dict": done})

    monkeypatch.setitem(sys.modules, "yt_dlp", types.SimpleNamespace(YoutubeDL=FakeYDL))
    before = threading.active_count()
    events = []
    downloads.fetch("https://archive.org/details/x", tmp_path, tmp_path, 10**9, lambda p, ph="download": events.append((ph, p)))
    time.sleep(1.2)  # un suivi oublié aurait encore signalé quelque chose
    assert threading.active_count() == before
    assert events[-1] == ("convert", 1.0)
    assert events.count(("convert", 0.0)) == 1  # un seul début signalé pour le chapitre 1
    assert ("convert", 0.5) in events  # début du chapitre 2 (la moitié du livre)


def test_downloads_listed_for_library(client, monkeypatch):
    """Bibliothèque commune : tous les fichiers préparés, avec le livre d'origine."""
    c = client()
    fake_ytdlp(monkeypatch, {"license": "Creative Commons Attribution license (reuse allowed)"})
    book = {"key": "9782070360024", "title": "L'Étranger", "authors": ["Albert Camus"], "cover": "/api/covers/x-l.webp"}
    a = c.post("/api/downloads", json={"url": "https://www.youtube.com/watch?v=a", "book": book}).json()
    b = c.post("/api/downloads", json={"url": "https://www.youtube.com/watch?v=b"}).json()
    wait_done(c, a["id"]), wait_done(c, b["id"])
    jobs = c.get("/api/downloads").json()
    assert {j["id"] for j in jobs} == {a["id"], b["id"]}
    assert next(j for j in jobs if j["id"] == a["id"])["book"] == book
    # livre retrouvé plus tard pour un fichier déjà prêt
    c.post("/api/downloads", json={"url": "https://www.youtube.com/watch?v=b", "book": book})
    assert c.get("/api/downloads").json()[0] == c.get(f"/api/downloads/{b['id']}").json()
    assert c.get(f"/api/downloads/{b['id']}").json()["book"]["title"] == "L'Étranger"
    # fichier supprimé du serveur : plus dans la bibliothèque
    import shutil
    shutil.rmtree(app.state.downloads.dir / a["id"])
    assert [j["id"] for j in c.get("/api/downloads").json()] == [b["id"]]


def test_download_book_attached_later(client, monkeypatch):
    c = client()
    fake_ytdlp(monkeypatch, {"license": "Creative Commons Attribution license (reuse allowed)"})
    job = c.post("/api/downloads", json={"url": "https://www.youtube.com/watch?v=sans-livre"}).json()
    wait_done(c, job["id"])
    book = {"key": "9782221243626", "title": "Les évadées", "authors": ["Marc Lévy"], "cover": None}
    other = book | {"key": "123", "title": "Autre"}
    assert c.put(f"/api/downloads/{job['id']}/book", json=book).json()["book"] == book
    assert c.put(f"/api/downloads/{job['id']}/book", json=other).json()["book"] == book  # le premier est gardé
    assert c.get("/api/downloads").json()[0]["book"] == book
    assert c.put("/api/downloads/00000000000000000000/book", json=book).status_code == 404


def test_download_single_track(client, monkeypatch):
    c = client()
    fake_ytdlp(monkeypatch, {"license": "Creative Commons Attribution license (reuse allowed)"})
    job = c.post("/api/downloads", json={"url": "https://www.youtube.com/watch?v=piste"}).json()
    wait_done(c, job["id"])
    assert c.get(f"/api/downloads/{job['id']}/tracks").json() == [{"index": 0, "name": "Titre.m4a", "size": 500}]
    r = c.get(f"/api/downloads/{job['id']}/tracks/0", headers={"Range": "bytes=0-4"})
    assert r.status_code == 206 and r.content == b"audio"


def test_admin_licenses(client, monkeypatch):
    c = client()
    monkeypatch.setattr(main.settings, "admin_password", "secret")
    fake_ytdlp(monkeypatch, {"license": "cc-by-nc"})
    url = "https://soundcloud.com/a/livre"
    assert c.get("/api/media/check", params={"url": url}).json()["allowed"] is True
    assert c.get("/api/admin/licenses").status_code == 401
    data = c.get("/api/admin/licenses", headers=ADMIN).json()
    assert [x["key"] for x in data["licenses"]][:3] == ["pd", "cc0", "cc-by"]
    assert data["seen"] == [{"license": "cc-by-nc", "count": 1, "key": "cc-by-nc", "allowed": True,
                             "reason": None, "example": url}]

    # NC refusée : effet immédiat sur le lien déjà contrôlé (restriction activée)
    rules = [{"key": "cc-by-nc", "enabled": False}]
    data = c.put("/api/admin/licenses", headers=ADMIN, json={"rules": rules, "require_license": True}).json()
    assert len(data["licenses"]) == 9 and data["seen"][0]["allowed"] is False
    check = c.get("/api/media/check", params={"url": url}).json()
    assert check["allowed"] is False and check["reason"] == "licence CC BY-NC non acceptée"
    assert c.post("/api/downloads", json={"url": url}).status_code == 403

    # synonyme : un texte inconnu ramené à une licence libre
    fake_ytdlp(monkeypatch, {"license": "Gemeinfrei"})
    url2 = "https://archive.org/details/x"
    assert c.get("/api/media/check", params={"url": url2}).json()["allowed"] is False
    c.put("/api/admin/licenses", headers=ADMIN,
          json={"rules": [{"key": "pd", "markers": ["  GEMEINFREI "]}], "require_license": True})
    assert c.get("/api/media/check", params={"url": url2}).json()["allowed"] is True

    # jamais de licence non libre ni de synonyme vide / trop large
    for marker in ("All rights reserved", "Standard YouTube License", "youtube", "license", "cc"):
        r = c.put("/api/admin/licenses", headers=ADMIN, json={"rules": [{"key": "pd", "markers": [marker]}]})
        assert r.status_code == 422, marker
    assert c.put("/api/admin/licenses", headers=ADMIN,
                 json={"rules": [{"key": "tous-droits", "enabled": True}]}).status_code == 422
    fake_ytdlp(monkeypatch, {"license": "all-rights-reserved"})
    assert c.get("/api/media/check", params={"url": "https://soundcloud.com/a/b"}).json()["allowed"] is False


def test_admin_custom_license(client, monkeypatch):
    c = client()
    monkeypatch.setattr(main.settings, "admin_password", "secret")
    fake_ytdlp(monkeypatch, {"license": "GNU Free Documentation License 1.3"})
    url = "https://archive.org/details/gfdl"
    # restriction activée : une licence inconnue n'est pas acceptée
    c.put("/api/admin/licenses", headers=ADMIN, json={"rules": [], "require_license": True})
    assert c.get("/api/media/check", params={"url": url}).json()["allowed"] is False

    fdl = {"key": "gnu-fdl", "custom": True, "label": "GNU FDL", "description": "documentation libre",
           "markers": ["GNU Free Documentation License"]}
    data = c.put("/api/admin/licenses", headers=ADMIN,
                 json={"rules": [fdl], "require_license": True}).json()
    assert data["licenses"][-1] == fdl | {"enabled": True, "markers": ["gnu free documentation license"]}
    assert data["seen"][0]["key"] == "gnu-fdl" and data["seen"][0]["allowed"] is True
    assert c.get("/api/media/check", params={"url": url}).json()["allowed"] is True
    # gardée au redémarrage
    assert c.get("/api/admin/licenses", headers=ADMIN).json()["licenses"][-1]["label"] == "GNU FDL"

    data = c.put("/api/admin/licenses", headers=ADMIN,
                 json={"rules": [fdl | {"enabled": False}], "require_license": True}).json()
    check = c.get("/api/media/check", params={"url": url}).json()
    assert check["allowed"] is False and check["reason"] == "licence GNU FDL non acceptée"
    data = c.put("/api/admin/licenses", headers=ADMIN, json={"rules": []}).json()  # supprimée
    assert len(data["licenses"]) == 9

    bad = [
        fdl | {"markers": []},                                   # rien pour la reconnaître
        fdl | {"label": " "},                                    # sans nom
        fdl | {"key": "cc-by"},                                  # clé d'une licence connue
        fdl | {"label": "Tous droits réservés"},                 # non libre
        fdl | {"markers": ["Standard YouTube License"]},
        fdl | {"key": "Pas Valide"},
    ]
    for rule in bad:
        assert c.put("/api/admin/licenses", headers=ADMIN, json={"rules": [rule]}).status_code == 422, rule
    assert c.put("/api/admin/licenses", headers=ADMIN, json={"rules": [fdl, fdl]}).status_code == 422
    # une licence non libre déclarée par la source reste refusée, même si un texte correspond
    c.put("/api/admin/licenses", headers=ADMIN,
          json={"rules": [fdl | {"markers": ["documentation"]}], "require_license": True})
    fake_ytdlp(monkeypatch, {"license": "Documentation - all rights reserved"})
    assert c.get("/api/media/check", params={"url": "https://archive.org/details/x2"}).json()["allowed"] is False


def test_youtube_playlist_refused(client, monkeypatch):
    c = client()
    fake_ytdlp(monkeypatch, {"license": "Creative Commons", "playlist": True, "extractor": "YoutubeTab"})
    check = c.get("/api/media/check", params={"url": "https://www.youtube.com/playlist?list=PL1"}).json()
    assert check["allowed"] is False


# ---------- comptes et invitations ----------

def _register(c, token, login="alice", password="motdepasse", confirm=None):
    return c.post("/api/auth/register", json={"token": token, "login": login, "password": password,
                                              "password_confirm": password if confirm is None else confirm})


def test_api_requires_session(client):
    c = client(signed_in=False)
    assert c.get("/api/books", params={"q": "camus"}).status_code == 401
    assert c.get("/api/downloads").status_code == 401
    assert c.get("/api/auth/me").status_code == 401
    assert c.get("/api/health").status_code == 200
    # le front (page de connexion) reste servi
    assert c.post("/api/invites").status_code == 401


def test_first_account_with_admin_setup_token(client):
    c = client(signed_in=False)
    assert c.portal.call(app.state.accounts.setup, "court")  # ADMIN_SETUP_TOKEN court accepté
    assert _register(c, "court", "Premier").status_code == 200
    c.portal.call(app.state.accounts.clear)
    assert c.portal.call(app.state.accounts.setup, "jeton-de-depart")
    assert c.get("/api/auth/invites/jeton-de-depart").json() == {"valid": True, "admin": True}
    assert c.get("/api/auth/invites/autre-jeton-faux").json()["valid"] is False
    r = _register(c, "jeton-de-depart", "Admin")
    assert r.status_code == 200 and r.json()["is_admin"] is True
    assert c.get("/api/auth/me").json()["login"] == "Admin"
    assert c.get("/api/books", params={"q": "camus"}).status_code == 200
    # l'administration est ouverte au compte administrateur, sans ADMIN_PASSWORD
    assert c.get("/api/admin/profiles").status_code == 200
    # jeton consommé ; un compte existe : plus de jeton d'administration au redémarrage
    assert c.get("/api/auth/invites/jeton-de-depart").json()["valid"] is False
    assert not c.portal.call(app.state.accounts.setup, "nouveau-jeton")
    assert c.get("/api/auth/invites/nouveau-jeton").json()["valid"] is False


def test_invite_link_single_use(client):
    c = client()
    a = c.post("/api/invites").json()
    b = c.post("/api/invites").json()
    assert a["token"] != b["token"] and a["path"] == f"/inscription/{a['token']}"
    other = TestClient(app)
    assert other.get(f"/api/auth/invites/{a['token']}").json() == {"valid": True, "admin": False}
    r = _register(other, a["token"], "bob")
    assert r.status_code == 200 and r.json() == {**r.json(), "login": "bob", "is_admin": False}
    assert other.get("/api/books", params={"q": "camus"}).status_code == 200
    # lien déjà utilisé
    third = TestClient(app)
    assert third.get(f"/api/auth/invites/{a['token']}").json()["valid"] is False
    assert _register(third, a["token"], "carol").status_code == 410
    # identifiant déjà pris (sans tenir compte de la casse), le lien reste utilisable
    assert _register(third, b["token"], "BOB").status_code == 409
    assert _register(third, b["token"], "carol").status_code == 200
    # invitations de l'utilisateur, avec qui les a utilisées
    used = {i["used_by"] for i in c.get("/api/invites").json()}
    assert used == {"bob", "carol"}


def test_register_validation(client):
    c = client()
    token = c.post("/api/invites").json()["token"]
    other = TestClient(app)
    assert _register(other, token, confirm="different").status_code == 422
    assert _register(other, token, password="court").status_code == 422
    assert _register(other, token, login="a b").status_code == 422
    assert _register(other, token, login="ab").status_code == 422
    assert _register(other, token).status_code == 200  # lien non consommé par les essais refusés


def test_login_logout(client):
    c = client()  # compte « lecteur » / « motdepasse »
    other = TestClient(app)
    assert other.post("/api/auth/login", json={"login": "lecteur", "password": "faux"}).status_code == 401
    assert other.post("/api/auth/login", json={"login": "inconnu", "password": "x"}).status_code == 401
    r = other.post("/api/auth/login", json={"login": "LECTEUR", "password": "motdepasse"})
    assert r.status_code == 200 and r.json()["login"] == "lecteur"
    assert "httponly" in r.headers["set-cookie"].lower()
    assert other.get("/api/downloads").status_code == 200
    assert other.post("/api/auth/logout").status_code == 204
    assert other.get("/api/downloads").status_code == 401
    assert c.get("/api/downloads").status_code == 200  # autre session intacte


def test_login_throttled(client):
    client()
    other = TestClient(app)
    for _ in range(10):
        other.post("/api/auth/login", json={"login": "lecteur", "password": "faux"})
    r = other.post("/api/auth/login", json={"login": "lecteur", "password": "motdepasse"})
    assert r.status_code == 429


def test_password_hashed():
    from app.auth import check_password, hash_password
    h = hash_password("motdepasse")
    assert "motdepasse" not in h and h.startswith("scrypt$")
    assert check_password("motdepasse", h) and not check_password("autre", h)


def test_admin_manages_users(client):
    c = client(signed_in=False)
    sign_in(c, "chef", admin=True)
    me = c.get("/api/admin/info").json()["user"]
    assert me["login"] == "chef" and me["is_admin"]
    # invitation créée depuis l'administration, puis utilisée
    inv = c.post("/api/admin/invites", json={}).json()
    bob = TestClient(app)
    assert _register(bob, inv["token"], "bob").status_code == 200
    users = {u["login"]: u for u in c.get("/api/admin/users").json()}
    assert set(users) == {"chef", "bob"} and users["bob"]["invited_by"] == "chef"
    assert users["bob"]["sessions"] == 1 and not users["bob"]["is_admin"]
    invites = c.get("/api/admin/invites").json()
    assert invites[0]["used_by"] == "bob" and invites[0]["created_by"] == "chef"
    bob_id, chef_id = users["bob"]["id"], users["chef"]["id"]

    # droits d'administration
    assert bob.get("/api/admin/users").status_code == 403
    r = c.patch(f"/api/admin/users/{bob_id}", json={"is_admin": True})
    assert {u["login"]: u["is_admin"] for u in r.json()} == {"chef": True, "bob": True}
    assert bob.get("/api/admin/users").status_code == 200  # pris en compte tout de suite
    assert c.patch(f"/api/admin/users/{chef_id}", json={"is_admin": False}).status_code == 409  # soi-même
    assert bob.patch(f"/api/admin/users/{chef_id}", json={"is_admin": False}).status_code == 200
    assert bob.patch(f"/api/admin/users/{bob_id}", json={"is_admin": False}).status_code == 409

    # nouveau mot de passe : les sessions du compte sont fermées
    assert bob.patch(f"/api/admin/users/{chef_id}", json={"password": "court"}).status_code == 422
    assert bob.patch(f"/api/admin/users/{chef_id}", json={"password": "nouveaumotdepasse"}).status_code == 200
    assert c.get("/api/downloads").status_code == 401
    assert c.post("/api/auth/login", json={"login": "chef", "password": "nouveaumotdepasse"}).status_code == 200

    # suppression : session fermée, compte inconnu ; pas soi-même
    assert bob.delete(f"/api/admin/users/{bob_id}").status_code == 409
    assert bob.delete(f"/api/admin/users/{chef_id}").status_code == 204
    assert c.get("/api/downloads").status_code == 401
    assert [u["login"] for u in bob.get("/api/admin/users").json()] == ["bob"]


def test_admin_revokes_invite(client):
    c = client(signed_in=False)
    sign_in(c, "chef", admin=True)
    inv = c.post("/api/admin/invites", json={"admin": True}).json()
    assert c.get(f"/api/auth/invites/{inv['token']}").json() == {"valid": True, "admin": True}
    [pending] = [i for i in c.get("/api/admin/invites").json() if not i["used_by"]]
    assert pending["admin"] and pending["used_by"] is None
    assert c.delete(f"/api/admin/invites/{pending['id']}").status_code == 204
    assert c.get(f"/api/auth/invites/{inv['token']}").json()["valid"] is False
    assert c.delete(f"/api/admin/invites/{pending['id']}").status_code == 404


def test_admin_deletes_audio(client, monkeypatch):
    c = client()  # membre
    fake_ytdlp(monkeypatch, {"license": "Creative Commons Attribution license (reuse allowed)"})
    a = c.post("/api/downloads", json={"url": "https://www.youtube.com/watch?v=a"}).json()
    b = c.post("/api/downloads", json={"url": "https://www.youtube.com/watch?v=b"}).json()
    wait_done(c, a["id"]), wait_done(c, b["id"])
    assert c.delete(f"/api/admin/downloads/{a['id']}").status_code == 403  # réservé aux admins

    admin = TestClient(app)
    assert _register(admin, c.post("/api/invites").json()["token"], "chef").status_code == 200
    app.state.db.conn.execute("UPDATE users SET is_admin = 1 WHERE login = 'chef'")
    app.state.accounts._cache.clear()
    listed = admin.get("/api/admin/downloads").json()
    assert {i["job"]["id"] for i in listed["items"]} == {a["id"], b["id"]}
    assert listed["total_bytes"] > 0 and all(i["disk_bytes"] > 0 for i in listed["items"])
    assert admin.delete(f"/api/admin/downloads/{a['id']}").status_code == 204
    assert not (app.state.downloads.dir / a["id"]).exists()
    # disparu de la bibliothèque commune et du serveur
    assert [j["id"] for j in c.get("/api/downloads").json()] == [b["id"]]
    assert c.get(f"/api/downloads/{a['id']}/file").status_code == 404
    assert admin.delete(f"/api/admin/downloads/{a['id']}").status_code == 404
    # le même lien peut être préparé à nouveau
    again = c.post("/api/downloads", json={"url": "https://www.youtube.com/watch?v=a"}).json()
    assert wait_done(c, again["id"])["status"] == "done"


# ---------- chapitres ----------

def test_silence_cuts():
    from app.chapters import silence_cuts
    hour = 3600
    # pauses ordinaires (~2 s) toutes les 30 s, et 4 longues pauses de chapitre
    pauses = [(t, 1.8 + (t % 7) / 20) for t in range(30, 3 * hour, 30)]
    long_ones = [(1200.0, 4.5), (2900.0, 5.0), (5000.0, 3.9), (5100.0, 4.2), (10790.0, 6.0)]
    cuts = silence_cuts(pauses + long_ones, 3 * hour)
    # 5000 et 5100 trop proches (parties de 5 min min.) : la plus longue gagne ; 10790 trop près de la fin
    assert cuts == [1200.0, 2900.0, 5100.0]
    assert silence_cuts(pauses + long_ones, 15 * 60) == []  # fichier court
    assert silence_cuts(pauses, 3 * hour) == []  # aucune pause hors du commun


def _fake_analysis(monkeypatch, file_chaps, duration, pauses):
    from app import chapters as ch
    monkeypatch.setattr(ch, "file_chapters", lambda path: (file_chaps, duration))
    monkeypatch.setattr(ch, "silences", lambda path: pauses)


def wait_chapters(c, jid):
    for _ in range(100):
        r = c.get(f"/api/downloads/{jid}/chapters").json()
        if r["status"] != "pending":
            return r
        time.sleep(0.05)
    raise AssertionError("chapitres jamais trouvés")


def test_chapters_from_file(client, monkeypatch):
    from app.chapters import Chapter
    c = client()
    fake_ytdlp(monkeypatch, {"license": "Creative Commons Attribution license (reuse allowed)"})
    _fake_analysis(monkeypatch, [Chapter(title="Chapitre 1 : Une fête", start=0), Chapter(title="Chapitre 2", start=4118)],
                   9000, [])
    job = c.post("/api/downloads", json={"url": "https://www.youtube.com/watch?v=chap"}).json()
    wait_done(c, job["id"])
    r = wait_chapters(c, job["id"])
    assert r == {"status": "ready", "source": "file",
                 "chapters": [{"title": "Chapitre 1 : Une fête", "start": 0.0}, {"title": "Chapitre 2", "start": 4118.0}]}
    # suppression : chapitres oubliés
    app.state.db.conn.execute("UPDATE users SET is_admin = 1")
    app.state.accounts._cache.clear()
    c.delete(f"/api/admin/downloads/{job['id']}")
    assert not app.state.db.conn.execute("SELECT 1 FROM download_chapters WHERE id = ?", (job["id"],)).fetchone()


def test_chapters_from_silences(client, monkeypatch):
    c = client()
    fake_ytdlp(monkeypatch, {"license": "Creative Commons Attribution license (reuse allowed)"})
    pauses = [(t, 2.0) for t in range(60, 7200, 60)] + [(1500.0, 5.0), (4000.0, 4.0)]
    _fake_analysis(monkeypatch, [], 7200, pauses)
    job = c.post("/api/downloads", json={"url": "https://www.youtube.com/watch?v=sil"}).json()
    wait_done(c, job["id"])
    r = wait_chapters(c, job["id"])
    assert r["source"] == "silence"
    assert r["chapters"] == [{"title": "Partie 1", "start": 0.0}, {"title": "Partie 2", "start": 1500.0},
                             {"title": "Partie 3", "start": 4000.0}]


def test_no_chapters_for_short_file(client, monkeypatch):
    c = client()
    fake_ytdlp(monkeypatch, {"license": "Creative Commons Attribution license (reuse allowed)"})
    _fake_analysis(monkeypatch, [], 600, [(300.0, 6.0)])
    job = c.post("/api/downloads", json={"url": "https://www.youtube.com/watch?v=court"}).json()
    wait_done(c, job["id"])
    assert wait_chapters(c, job["id"]) == {"status": "none", "source": None, "chapters": []}
    assert c.get("/api/downloads/00000000000000000000/chapters").status_code == 404


# --- items : résultats web identifiés (livre audio / ebook) ---
def test_item_names_cleaned():
    from app.items import catalog_queries, catalog_query, clean_name
    t = "Le seigneur des anneaux : Livre 3 - Livre Audio (Les Deux Tours - Partie 1) - YouTube"
    assert clean_name(t, "youtube.com") == "Le seigneur des anneaux – Livre 3 – Les Deux Tours – Partie 1"
    assert catalog_query(t, "youtube.com") == "Le seigneur des anneaux Les Deux Tours"
    t = "Marc Levy - Les Évadées - Partie 1 | Livres Audio Gratuit Complet"
    assert clean_name(t, "youtube.com") == "Marc Levy – Les Évadées – Partie 1"
    assert catalog_query(t, "youtube.com") == "Marc Levy Les Évadées"
    t = "L'Étranger - ebook (ePub) - Albert Camus - Achat ebook | fnac"
    assert clean_name(t, "fnac.com") == "L'Étranger – Albert Camus"
    assert clean_name("Les Évadées - Partie 1 Ebook au format ePub à télécharger - Vivlio",
                      "shop.vivlio.com") == "Les Évadées – Partie 1"
    t = "Les Évadées eBook de Marc Levy - EPUB Livre | Rakuten Kobo France"
    assert clean_name(t, "kobo.com") == "Les Évadées de Marc Levy"
    assert catalog_query("`Le Seigneur des anneaux – Partie 2 – Auteur inconnu | Fantaisie | Livre Audio`",
                         "youtube.com") == "Le Seigneur des anneaux"
    assert catalog_queries("La fille de papier de Guillaume Musso | Thriller psychologique Livre Audio",
                           "youtube.com") == ["La fille de papier de Guillaume Musso"]
    assert catalog_queries("Marc Levy - La première nuit", "youtube.com") == [
        "Marc Levy La première nuit", "Marc Levy", "La première nuit"]


def test_best_match_prefers_cited_author():
    from app.items import best_match
    from app.models import Book
    guide = Book(id="g", title="Une autre idée du bonheur de Marc Levy", authors=["Sybille Mortier"])
    real = Book(id="r", title="Une autre idée du bonheur", authors=["Marc Levy"])
    assert best_match([guide, real], "Marc Levy - Une autre idée du bonheur | Livres Audio", None) is real
    whole = Book(id="s", title="Le Seigneur des anneaux", authors=["J.R.R. Tolkien"])
    part = Book(id="t", title="Les Deux Tours", authors=["J.R.R. Tolkien"])
    assert best_match([whole, part], "Le seigneur des anneaux : Livre 3 (Les Deux Tours - Partie 1)", None) is part
    p1 = Book(id="p1", title="Les Évadées. Partie 1", authors=["Marc Levy"])
    p2 = Book(id="p2", title="Les Évadées. Partie 2", authors=["Marc Levy"])
    assert best_match([p2, p1], "Marc Levy - Les Évadées - Partie 1 | Livres Audio", None) is p1


def test_item_matches_book():
    from app.items import matches_book, same_work
    from app.models import Book
    evadees = Book(id="a", title="Les Evadées. partie 1", authors=["Marc Lévy"])
    assert matches_book(evadees, "Marc Levy - Les Évadées - Partie 2 | Livres Audio Gratuit Complet")
    assert not matches_book(evadees, "Marc Lévy - Une fille comme elle | Livres Audio Gratuit Complet")
    assert not matches_book(evadees, "Les évadés de la nuit")  # titre d'un mot : auteur exigé
    sda = Book(id="b", title="Le Seigneur des anneaux", authors=["J.R.R. Tolkien"])
    assert matches_book(sda, "Le seigneur des anneaux : Livre 5 - Livre Audio (Le Retour du Roi - Partie 1)")
    assert not matches_book(sda, "Contes & Légendes inachevés - Le Premier Age - Tome 1")
    assert not matches_book(Book(id="w", title="Deux pour tous", authors=["Martin Winckler"]),
                            "Tous les ebooks de Marc LEVY en MP3 et EPUB - Numilog.com")
    assert same_work(evadees, Book(id="c", title="Les évadées : roman", authors=["Levy, Marc"]))
    assert not same_work(evadees, Book(id="d", title="Les évadées", authors=["Jean Dupont"]))


AUDIO_RESULTS = {"results": [
    {"title": "Albert Camus - L'Étranger - Partie 1 | Livre audio", "url": "https://www.youtube.com/watch?v=etr1",
     "thumbnail": "https://i.ytimg.com/vi/etr1/hqdefault.jpg", "length": 7200},
    {"title": "Albert Camus - La Peste | Livre audio complet", "url": "https://www.youtube.com/watch?v=peste"},
    {"title": "Musique relaxante pour dormir", "url": "https://www.youtube.com/watch?v=zzz"},
]}


def wait_items(c, path):
    for _ in range(100):
        body = c.get(path).json()
        if not body["pending"]:
            return body
        time.sleep(0.05)
    raise AssertionError("identification trop longue")


def test_items_identified_and_saved(client, monkeypatch):
    c = searx_client(client, monkeypatch, answer=lambda q: AUDIO_RESULTS)
    assert {k["key"]: k["item_kind"] for k in c.get("/api/link-kinds").json()} == {"ebook": "text", "audiobook": "audio"}
    path = "/api/books/9782070360024/items/audiobook"
    first = c.get(path).json()
    assert first["item_kind"] == "audio" and len(first["items"]) == 3
    by_url = {i["url"]: i for i in first["items"]}
    same = by_url["https://www.youtube.com/watch?v=etr1"]
    # le résultat qui cite le livre de la page est identifié tout de suite
    assert same["status"] == "ready" and same["match"] == "same" and same["book"]["title"] == "L'Étranger"
    assert same["name"] == "Albert Camus – L'Étranger – Partie 1" and same["duration"] == 120
    assert same["thumbnail"] == "https://i.ytimg.com/vi/etr1/hqdefault.jpg" and same["kind"] == "audio"
    body = wait_items(c, path)  # les autres : cherchés dans les catalogues en tâche de fond
    by_url = {i["url"]: i for i in body["items"]}
    peste = by_url["https://www.youtube.com/watch?v=peste"]
    assert peste["match"] == "other" and peste["book"]["title"] == "La Peste"
    assert peste["book"]["authors"] == ["Albert Camus"]
    assert by_url["https://www.youtube.com/watch?v=zzz"]["match"] == "unknown"
    assert by_url["https://www.youtube.com/watch?v=zzz"]["book"] is None
    # enregistrés : page détail de l'item
    item = c.get(f"/api/items/{peste['id']}").json()
    assert item["book"]["title"] == "La Peste" and item["kind"] == "audio" and item["match"] is None
    assert c.get("/api/items/0000000000000000").status_code == 404
    assert app.state.db.conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 3


def test_ebook_items_are_text(client, monkeypatch):
    c = searx_client(client, monkeypatch)
    body = wait_items(c, "/api/books/9782070360024/items/ebook")
    assert body["item_kind"] == "text"
    fnac = next(i for i in body["items"] if i["domain"] == "fnac.com")
    assert fnac["kind"] == "text" and fnac["match"] == "same" and fnac["name"] == "L'Étranger – Albert Camus"


def test_library_has_audio_and_text_items(client, monkeypatch):
    """Bibliothèque : un livre en audio (fichier préparé) et en ebook (ajouté) y est deux fois."""
    calls = []
    c = searx_client(client, monkeypatch, queries=calls)
    fake_ytdlp(monkeypatch, {"title": "Albert Camus - L'Étranger | Livre audio"})
    c.get("/api/books/9782070360024")  # fiche en base
    ebook = next(i for i in wait_items(c, "/api/books/9782070360024/items/ebook")["items"] if i["domain"] == "fnac.com")
    assert ebook["saved"] is False
    assert c.get("/api/library").json() == []
    # livre audio préparé : dans la bibliothèque d'office, en item audio rattaché au livre
    url = "https://www.youtube.com/watch?v=etranger"
    book = {"key": "9782070360024", "title": "L'Étranger", "authors": ["Albert Camus"]}
    job = c.post("/api/downloads", json={"url": url, "book": book}).json()
    assert wait_done(c, job["id"])["status"] == "done"
    lib = c.get("/api/library").json()
    assert [(e["item"]["kind"], e["job"]["id"]) for e in lib] == [("audio", job["id"])]
    audio = lib[0]["item"]
    assert audio["book"]["title"] == "L'Étranger" and audio["name"] == "Albert Camus – L'Étranger"
    assert c.get(f"/api/items/{audio['id']}").json()["url"] == url
    # ebook ajouté à la main
    r = c.put(f"/api/items/{ebook['id']}/library")
    assert r.status_code == 200 and r.json()["saved"] is True
    lib = c.get("/api/library").json()
    assert [e["item"]["kind"] for e in lib] == ["audio", "text"]
    assert lib[1]["job"] is None and lib[1]["item"]["book"]["title"] == "L'Étranger"
    assert c.get(f"/api/items/{ebook['id']}").json()["saved"] is True
    assert c.delete(f"/api/items/{ebook['id']}/library").json()["saved"] is False
    assert [e["item"]["kind"] for e in c.get("/api/library").json()] == ["audio"]
    assert c.put("/api/items/0000000000000000/library").status_code == 404


def test_audio_info_parsed(monkeypatch):
    import subprocess
    from app import chapters as ch
    out = json.dumps({"streams": [{"codec_name": "aac", "profile": "LC", "bit_rate": "127998",
                                   "sample_rate": "44100", "channels": 2}],
                      "format": {"duration": "3600.5", "bit_rate": "130000"}})
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, out, ""))
    info = ch.audio_info(Path("x.m4a"))
    assert info.model_dump() == {"codec": "aac", "profile": "LC", "bitrate": 128, "sample_rate": 44100,
                                 "channels": 2, "duration": 3600.5}
    out = json.dumps({"streams": [{"codec_name": "mp3", "profile": "unknown", "sample_rate": "22050",
                                   "channels": 1}], "format": {"bit_rate": "64000"}})
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, out, ""))
    info = ch.audio_info(Path("x.mp3"))
    assert (info.codec, info.profile, info.bitrate, info.channels) == ("mp3", None, 64, 1)


def test_download_records_audio_format(client, monkeypatch):
    from app import chapters as ch
    c = client()
    fake_ytdlp(monkeypatch, {})
    monkeypatch.setattr(ch, "audio_info", lambda path: ch.AudioInfo(codec="aac", bitrate=128, sample_rate=44100,
                                                                     channels=2, duration=60.0))
    job = c.post("/api/downloads", json={"url": "https://www.youtube.com/watch?v=fmt"}).json()
    done = wait_done(c, job["id"])
    assert done["audio"]["codec"] == "aac" and done["audio"]["bitrate"] == 128
    assert c.get("/api/downloads").json()[0]["audio"]["sample_rate"] == 44100
