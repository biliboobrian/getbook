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


@lru_cache
def get_settings() -> Settings:
    return Settings()
