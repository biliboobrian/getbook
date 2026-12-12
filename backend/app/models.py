from pydantic import BaseModel, Field


class Book(BaseModel):
    id: str
    title: str
    subtitle: str | None = None
    authors: list[str] = Field(default_factory=list)
    publisher: str | None = None
    published_date: str | None = None
    description: str | None = None
    isbn_13: str | None = None
    isbn_10: str | None = None
    page_count: int | None = None
    categories: list[str] = Field(default_factory=list)
    language: str | None = None
    cover_url: str | None = None
    thumbnail_url: str | None = None
    sources: list[str] = Field(default_factory=list)
    links: dict[str, str] = Field(default_factory=dict)
    openlibrary_work: str | None = None  # ex. OL45804W, pour récupérer le synopsis


class SearchResponse(BaseModel):
    query: str
    books: list[Book]
    errors: list[str] = Field(default_factory=list)


class DescriptionResponse(BaseModel):
    work: str
    description: str | None = None
