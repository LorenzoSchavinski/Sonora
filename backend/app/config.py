from pydantic_settings import BaseSettings
from functools import lru_cache
from typing import Literal

# The OpenAI-compatible `reasoning_effort` vocabulary.
ReasoningEffort = Literal["none", "minimal", "low", "medium", "high"]


class Settings(BaseSettings):
    # App
    APP_NAME: str = "Sonora"
    DEBUG: bool = True

    # Persistence
    DATABASE_URL: str = "sqlite+aiosqlite:///./backend/sonora.db"
    PERSISTENCE_MAX_ATTEMPTS: int = 5
    PERSISTENCE_RETRY_DELAYS_SECONDS: tuple[float, ...] = (1.0, 2.0, 4.0, 8.0)
    PERSISTENCE_DRAIN_TIMEOUT_SECONDS: float = 5.0
    PERSISTENCE_POLL_SECONDS: float = 0.1

    # LLM
    NVIDIA_API_KEY: str = ""
    NVIDIA_MODEL: str = "minimaxai/minimax-m2.7"
    HUGGINGFACE_API_KEY: str | None = None
    HUGGINGFACE_MODEL: str = "deepseek-ai/DeepSeek-V3.2-Exp:novita"
    # Per-account SambaNova keys, tried _3 then _2 then _1.
    SAMBANOVA_API_KEY_1: str = ""
    SAMBANOVA_API_KEY_2: str = ""
    SAMBANOVA_API_KEY_3: str = ""
    # Default chat model for SambaNova (used by everything except profile gen).
    SAMBANOVA_MODEL: str = "gpt-oss-120b"
    # Profile generation only; other calls use SAMBANOVA_MODEL.
    SAMBANOVA_PROFILE_MODEL: str = "DeepSeek-V3.2"
    # "low" | "medium" | "high". Applied only to gpt-oss-* models.
    SAMBANOVA_REASONING_EFFORT: str = "low"
    GOOGLE_AI_STUDIO_API_KEY: str | None = None
    GROQ_API_KEY: str | None = None
    AI_GATEWAY_API_KEY: str = ""
    # Seconds per provider call; the SDK default (~600s) parks a turn on a hang. [TUNE]
    LLM_TIMEOUT_SECONDS: float = 60.0

    # Per-role model assignment. Provider must be a name registered in
    # app/llm/roles.py.
    PLANNER_PROVIDER: str = "groq"
    PLANNER_MODEL: str = ""
    PROPOSER_PROVIDER: str = "gemini"
    PROPOSER_MODEL: str = "gemini-flash-latest"
    PROFILE_PROVIDER: str = "gemini"
    PROFILE_MODEL: str = "gemini-flash-latest"
    RESPONDER_PROVIDER: str = "gemini"
    RESPONDER_MODEL: str = "gemini-flash-latest"

    # Optional per-role reasoning effort for the primary model; unset keeps the provider default.
    PLANNER_REASONING_EFFORT: ReasoningEffort | None = None
    PROPOSER_REASONING_EFFORT: ReasoningEffort | None = None
    PROFILE_REASONING_EFFORT: ReasoningEffort | None = None
    RESPONDER_REASONING_EFFORT: ReasoningEffort | None = None

    # Optional per-role fallback, off by default; both halves required when set.
    # Tried once after the primary exhausts its retry on a provider outage.
    PLANNER_FALLBACK_PROVIDER: str = ""
    PLANNER_FALLBACK_MODEL: str = ""
    PROPOSER_FALLBACK_PROVIDER: str = ""
    PROPOSER_FALLBACK_MODEL: str = ""
    PROFILE_FALLBACK_PROVIDER: str = ""
    PROFILE_FALLBACK_MODEL: str = ""
    RESPONDER_FALLBACK_PROVIDER: str = ""
    RESPONDER_FALLBACK_MODEL: str = ""

    # Optional per-role reasoning effort for the fallback model; unset keeps the provider default.
    PLANNER_FALLBACK_REASONING_EFFORT: ReasoningEffort | None = None
    PROPOSER_FALLBACK_REASONING_EFFORT: ReasoningEffort | None = None
    PROFILE_FALLBACK_REASONING_EFFORT: ReasoningEffort | None = None
    RESPONDER_FALLBACK_REASONING_EFFORT: ReasoningEffort | None = None

    # Catalog
    # comma-separated subset of: deezer, itunes, youtube, spotify (case/space tolerant)
    CATALOG_PROVIDERS: str = "deezer,itunes,youtube,spotify"
    SPOTIFY_CLIENT_ID: str = ""
    SPOTIFY_CLIENT_SECRET: str = ""
    YOUTUBE_API_KEY: str = ""
    YTMUSIC_OAUTH_FILE: str = ""

    # Last.fm enrich
    LASTFM_API_KEY: str = ""
    DISCOGS_TOKEN: str = ""

    # DeepL free API; empty leaves pt-BR profile summaries in English.
    DEEPL_API_KEY: str = ""

    # MusicBrainz (local DB enricher; primary source for genres/tags/release-date)
    MUSICBRAINZ_DB_URL: str = "postgresql://musicbrainz:musicbrainz@localhost:5432/musicbrainz_db"
    MUSICBRAINZ_ENABLED: bool = True
    MUSICBRAINZ_POOL_MIN: int = 1
    MUSICBRAINZ_POOL_MAX: int = 10
    MUSICBRAINZ_QUERY_TIMEOUT: float = 10.0
    # MusicBrainz wants a contactable User-Agent; set a real contact in .env.
    MUSICBRAINZ_USER_AGENT: str = "Sonora/0.1 (+set MUSICBRAINZ_USER_AGENT)"
    # Auto-start the musicbrainz-docker stack on backend startup (best-effort).
    MUSICBRAINZ_AUTOSTART: bool = True
    # Path to the cloned musicbrainz-docker repository.
    MUSICBRAINZ_DOCKER_REPO: str = ""

    # The lane does not exist yet: enabling this logs a warning and proceeds.
    TOPUP_LANE_ENABLED: bool = False

    # Cross-script identity; OFF collapses it to the exact dedup key.
    ALIAS_IDENTITY_ENABLED: bool = True

    # Per-provider enrichment budgets in seconds; a breach skips that source.
    ENRICH_TIMEOUT_MB: float = 10.0
    ENRICH_TIMEOUT_LASTFM: float = 3.0
    ENRICH_TIMEOUT_DEEZER: float = 8.0
    ENRICH_TIMEOUT_DISCOGS: float = 10.0
    # Older records are still served, then refreshed off the hot path. [TUNE]
    ENRICH_CACHE_TTL_DAYS: int = 30
    # Shorter TTL for a cascade that filled nothing, so one bad run is cheap.
    ENRICH_EMPTY_CACHE_TTL_HOURS: int = 12

    model_config = {
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "extra": "ignore",
    }


@lru_cache
def get_settings() -> Settings:
    return Settings()
