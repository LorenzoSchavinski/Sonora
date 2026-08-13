from pydantic_settings import BaseSettings
from functools import lru_cache


class Settings(BaseSettings):
    # App
    APP_NAME: str = "Sonora"
    DEBUG: bool = True

    # Persistence
    DATABASE_URL: str = "sqlite+aiosqlite:///./backend/sonora.db"
    SESSION_COOKIE_NAME: str = "sonora_session"

    # LLM
    NVIDIA_API_KEY: str = ""
    NVIDIA_MODEL: str = "minimaxai/minimax-m2.7"
    HUGGINGFACE_API_KEY: str | None = None
    HUGGINGFACE_MODEL: str = "deepseek-ai/DeepSeek-V3.2-Exp:novita"
    # Per-account SambaNova keys for the fallback chain. Highest preference is
    # SAMBANOVA_API_KEY_3, then _2, then _1.
    SAMBANOVA_API_KEY_1: str = ""
    SAMBANOVA_API_KEY_2: str = ""
    SAMBANOVA_API_KEY_3: str = ""
    # Default chat model for SambaNova (used by everything except profile gen).
    SAMBANOVA_MODEL: str = "gpt-oss-120b"
    # Profile-generation-only model (initial profile from taste description or
    # imported playlist). Other LLM calls use SAMBANOVA_MODEL.
    SAMBANOVA_PROFILE_MODEL: str = "DeepSeek-V3.2"
    # "low" | "medium" | "high". Applied only to gpt-oss-* models.
    SAMBANOVA_REASONING_EFFORT: str = "low"
    GOOGLE_AI_STUDIO_API_KEY: str | None = None
    GROQ_API_KEY: str | None = None

    # Per-role model assignment (v2 pipeline), chosen by benchmark. Provider must
    # be one of the names registered in app/llm/roles.py.
    PLANNER_PROVIDER: str = "groq"
    PLANNER_MODEL: str = "llama-3.3-70b-versatile"
    PROPOSER_PROVIDER: str = "gemini"
    PROPOSER_MODEL: str = "gemini-flash-latest"
    PROFILE_PROVIDER: str = "gemini"
    PROFILE_MODEL: str = "gemini-flash-latest"
    RESPONDER_PROVIDER: str = "gemini"
    RESPONDER_MODEL: str = "gemini-flash-latest"

    # Catalog
    # comma-separated subset of: deezer, itunes, youtube, spotify (case/space tolerant)
    CATALOG_PROVIDERS: str = "deezer,itunes,youtube,spotify"
    SPOTIFY_CLIENT_ID: str = ""
    SPOTIFY_CLIENT_SECRET: str = ""
    YOUTUBE_API_KEY: str = ""  # 
    YTMUSIC_OAUTH_FILE: str = ""  #

    # Last.fm enrich
    LASTFM_API_KEY: str = ""
    DISCOGS_TOKEN: str = ""

    # MusicBrainz (local DB enricher; primary source for genres/tags/release-date)
    MUSICBRAINZ_DB_URL: str = "postgresql://musicbrainz:musicbrainz@localhost:5432/musicbrainz_db"
    MUSICBRAINZ_ENABLED: bool = True
    MUSICBRAINZ_POOL_MIN: int = 1
    MUSICBRAINZ_POOL_MAX: int = 5
    MUSICBRAINZ_QUERY_TIMEOUT: float = 10.0
    MUSICBRAINZ_USER_AGENT: str = "Sonora/0.1 (lorenzoeulalio@gmail.com)"
    # Auto-start the musicbrainz-docker stack on backend startup (best-effort).
    MUSICBRAINZ_AUTOSTART: bool = True
    # Override path to the cloned musicbrainz-docker repository (must contain
    # docker-compose.yml + compose/publishing-db-port.yml).
    MUSICBRAINZ_DOCKER_REPO: str = ""

    model_config = {
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "extra": "ignore",
    }


@lru_cache
def get_settings() -> Settings:
    return Settings()
