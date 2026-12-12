import httpx
import pytest
from fastapi.testclient import TestClient

from app import main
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


def handler_factory(google_status=200, ol_status=200, bnf_status=200, sudoc_status=200):
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "www.googleapis.com":
            return httpx.Response(google_status, json=GOOGLE)
        if req.url.host == "catalogue.bnf.fr":
            return httpx.Response(bnf_status, content=BNF_XML.encode())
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
    from app.sources import bnf, sudoc, wikipedia
    for t in (bnf.throttle, sudoc.throttle, wikipedia.throttle):
        t.reset()
        t.min_interval = 0
    yield


@pytest.fixture
def client():
    def make(**kw):
        main.cache.data.clear()
        c = TestClient(app)
        c.__enter__()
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
    assert b["thumbnail_url"].startswith("https://") and "edge=curl" not in b["thumbnail_url"]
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
    assert "cb48853008g" in b["cover_url"]


def test_search_partial_failure(client):
    r = client(google_status=503).get("/api/books", params={"q": "camus"})
    assert r.status_code == 200
    assert r.json()["errors"] == ["Google Books indisponible"]
    assert len(r.json()["books"]) == 3  # BnF + Sudoc (même ISBN, fusionnés) + 2 OL - 1 fusion


def test_search_all_sources_down(client):
    r = client(google_status=500, ol_status=500, bnf_status=500, sudoc_status=500).get("/api/books", params={"q": "camus"})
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
    main.cache.data.clear()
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
    main.cache.data.clear()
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


def test_isbn_cover_fallback():
    from app.merge import add_isbn_covers
    from app.models import Book

    b = add_isbn_covers([Book(id="x", title="t", isbn_13="9782221243626")])[0]
    assert b.cover_url == "https://covers.openlibrary.org/b/isbn/9782221243626-L.jpg?default=false"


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
