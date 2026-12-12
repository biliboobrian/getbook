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
OPENLIB = {
    "docs": [
        {   # même livre (même ISBN) : doit être fusionné
            "key": "/works/OL1W", "title": "L'étranger", "author_name": ["Albert Camus"],
            "isbn": ["9782070360024"], "cover_i": 42, "number_of_pages_median": 185,
        },
        {"key": "/works/OL2W", "title": "La Peste", "author_name": ["Albert Camus"]},
    ]
}


def handler_factory(google_status=200, ol_status=200):
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "www.googleapis.com":
            return httpx.Response(google_status, json=GOOGLE)
        if req.url.path == "/search.json":
            return httpx.Response(ol_status, json=OPENLIB)
        if req.url.path == "/works/OL1W.json":
            return httpx.Response(200, json={"description": {"value": "Un roman."}})
        return httpx.Response(404)
    return handler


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
    assert [b["title"] for b in books] == ["L'Étranger", "La Peste"]
    b = books[0]
    assert b["sources"] == ["google_books", "openlibrary"]
    assert b["description"] == "Aujourd'hui, maman est morte."
    assert b["page_count"] == 185  # complété par Open Library
    assert b["thumbnail_url"].startswith("https://") and "edge=curl" not in b["thumbnail_url"]
    assert b["openlibrary_work"] == "OL1W"


def test_search_partial_failure(client):
    r = client(google_status=503).get("/api/books", params={"q": "camus"})
    assert r.status_code == 200
    assert r.json()["errors"] == ["Google Books indisponible"]
    assert len(r.json()["books"]) == 2


def test_search_all_sources_down(client):
    r = client(google_status=500, ol_status=500).get("/api/books", params={"q": "camus"})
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
