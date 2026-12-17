from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # Clé Google Books optionnelle (quota plus élevé). Sans clé : ~1000 requêtes/jour.
    google_books_api_key: str | None = None
    request_timeout: float = 10.0
    # Mot de passe de l'administration (/admin) ; vide = administration désactivée
    admin_password: str | None = None
    # Jeton d'inscription du premier compte (administrateur), utilisable tant qu'aucun compte
    # n'existe : /inscription/<jeton>. Vide = jeton aléatoire, écrit dans les logs au démarrage.
    admin_setup_token: str | None = None
    # Instance SearXNG privée (boutons Ebook / Audiobook), ex. http://searxng:8080
    searxng_url: str | None = None
    web_links_ttl: int = 3 * 24 * 3600  # liens ebook / livre audio en cache
    # Téléchargement (yt-dlp) des liens vidéo / audio (YouTube, Vimeo, archive.org…)
    downloads_enabled: bool = True
    download_max_file_mb: int = 2048  # par fichier
    downloads_max_gb: float = 10.0  # place totale ; les moins récemment demandés sont supprimés
    downloads_keep_days: int = 30
    downloads_concurrent: int = Field(default=3, ge=1, le=10)  # préparations simultanées
    # Cache serveur (SQLite + jaquettes WebP) : dossier persistant
    data_dir: str = "data"
    search_ttl: int = 24 * 3600  # recherche valide (toutes les sources ont répondu)
    partial_search_ttl: int = 600  # recherche incomplète (une source en panne) : réessai vite
    book_ttl: int = 7 * 24 * 3600  # fiche complète d'un livre
    stale_keep: int = 90 * 24 * 3600  # garde les recherches périmées (secours si sources en panne)
    # Dossier du front compilé, servi à la racine (vide/absent en dev)
    static_dir: str = "static"
    user_agent: str = "getbook/0.1"
    # Contact (e-mail ou URL) transmis aux sources dans l'en-tête User-Agent.
    # Exigé par Wikipédia (sinon désactivée), apprécié par Open Library.
    contact: str | None = None

    @property
    def full_user_agent(self) -> str:
        return f"{self.user_agent} ({self.contact})" if self.contact else self.user_agent


@lru_cache
def get_settings() -> Settings:
    return Settings()
