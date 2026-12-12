from functools import lru_cache

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # Clé Google Books optionnelle (quota plus élevé). Sans clé : ~1000 requêtes/jour.
    google_books_api_key: str | None = None
    request_timeout: float = 10.0
    cache_ttl: int = 3600  # secondes de cache des réponses (ménage les sources)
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
