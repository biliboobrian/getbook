"""Types de recherche web (Ebook, Audiobook…) configurables depuis l'administration :
requêtes à variables, mode d'exécution, options SearXNG, sites préférés / exclus."""
import hashlib
import re
import string
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from .fuzzy import main_title
from .models import Book

# Variables utilisables dans les requêtes
FIELDS = {
    "title": "titre principal (sans « partie 1 », sous-titre…)",
    "full_title": "titre complet",
    "author": "premier auteur",
    "authors": "tous les auteurs",
    "isbn": "ISBN-13 (ou ISBN-10)",
    "publisher": "éditeur",
    "year": "année de publication",
}


def _template_fields(template: str) -> set[str]:
    names = set()
    for _, name, spec, conv in string.Formatter().parse(template):
        if name is None:
            continue
        if spec or conv or not name:
            raise ValueError(f"variable invalide dans « {template} » : utiliser {{title}}, {{author}}…")
        names.add(name)
    return names


def _domains(values: list[str]) -> list[str]:
    out = []
    for v in values:
        v = re.sub(r"^https?://", "", v.strip().lower()).split("/")[0].removeprefix("www.")
        if v and v not in out:
            out.append(v)
    return out


class LinkProfile(BaseModel):
    key: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,30}$", description="identifiant (url)")
    label: str = Field(min_length=1, max_length=40)
    icon: str = Field(default="", max_length=8)
    enabled: bool = True
    order: int = 0
    queries: list[str] = Field(min_length=1, max_length=10)
    mode: Literal["all", "fallback"] = "all"  # toutes les requêtes / la suivante si rien
    language: str = Field(default="auto", max_length=5)  # auto = langue de l'utilisateur
    categories: str = Field(default="general", max_length=100)
    engines: str = Field(default="", max_length=300)  # vide = moteurs par défaut de SearXNG
    max_results: int = Field(default=15, ge=1, le=50)
    prefer_domains: list[str] = Field(default_factory=list, max_length=50)
    exclude_domains: list[str] = Field(default_factory=list, max_length=200)
    only_domains: list[str] = Field(default_factory=list, max_length=200)  # si rempli : seuls ces sites
    # durée minimale (minutes) : résultat plus court masqué (extraits, bandes-annonces) ; 0 = pas de filtre
    min_duration: int = Field(default=0, ge=0, le=6000)
    require_duration: bool = False  # masquer aussi les résultats dont la durée est inconnue
    # type des items créés : audio (livre audio) ou texte (ebook) ; vide = déduit de l'identifiant
    item_kind: Literal["audio", "text"] | None = None

    @field_validator("queries")
    @classmethod
    def _check_queries(cls, queries: list[str]) -> list[str]:
        out = []
        for q in queries:
            q = " ".join(q.split())
            if not q:
                continue
            if len(q) > 200:
                raise ValueError("requête trop longue (200 caractères max)")
            unknown = _template_fields(q) - FIELDS.keys()
            if unknown:
                raise ValueError(f"variable inconnue : {', '.join(sorted(unknown))}")
            out.append(q)
        if not out:
            raise ValueError("au moins une requête")
        return out

    @field_validator("prefer_domains", "exclude_domains", "only_domains")
    @classmethod
    def _check_domains(cls, values: list[str]) -> list[str]:
        return _domains(values)

    @property
    def kind(self) -> Literal["audio", "text"]:
        return self.item_kind or ("audio" if "audio" in self.key else "text")

    @property
    def version(self) -> str:
        """Change à chaque modification : invalide les liens en cache."""
        return hashlib.sha1(self.model_dump_json().encode()).hexdigest()[:10]


class LinkKind(BaseModel):
    """Bouton affiché sur la page livre."""
    key: str
    label: str
    icon: str
    item_kind: Literal["audio", "text"] = "text"


def render(template: str, book: Book) -> str:
    values = {
        "title": main_title(book.title),
        "full_title": book.title,
        "author": book.authors[0] if book.authors else "",
        "authors": " ".join(book.authors),
        "isbn": book.isbn_13 or book.isbn_10 or "",
        "publisher": book.publisher or "",
        "year": (re.search(r"\d{4}", book.published_date or "") or [""])[0],
    }
    query = template.format_map(values)
    query = query.replace('""', "")  # variable vide entre guillemets
    return " ".join(query.split())


DEFAULT_PROFILES = [
    LinkProfile(
        key="ebook", label="Ebook", icon="📖", order=1, mode="all", item_kind="text",
        queries=['"{title}" {author} ebook epub', '"{title}" {author} ebook'],
        prefer_domains=["kobo.com", "vivlio.com", "fnac.com", "leslibraires.fr", "amazon.fr"],
    ),
    LinkProfile(
        key="audiobook", label="Audiobook", icon="🎧", order=2, mode="all", item_kind="audio",
        queries=['"{title}" {author} livre audio', '"{title}" {author} audiobook'],
        prefer_domains=["audible.fr", "bookdoreille.com", "lizzie.audio", "kobo.com"],
    ),
]
