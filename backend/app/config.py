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
    # Wall-clock budget for a single provider call. The OpenAI SDK's own
    # default (~600s) is far longer than any chat turn should hold a request
    # open, so a hung provider would park the caller instead of failing into
    # the pipeline's retry/fallback path. [TUNE]
    LLM_TIMEOUT_SECONDS: float = 60.0

    # Retry backoff bounds, per LLM stage. Each stage retries a rate-limited or
    # faulting provider once, waiting as long as the provider's Retry-After asks
    # — which on a Groq 429 can be ~8-12s, most of the pipeline's 25s wall
    # (spec §14). So each stage bounds that wait to what it can afford: waits
    # above MAX_DELAY are truncated to it, and waits above SKIP_ABOVE are not
    # retried at all (the stage takes its own failure path immediately, with
    # the rest of the wall intact). The planner is one call with the whole wall
    # still ahead of it, so it can afford the most; the proposer and responder
    # run after retrieval and enrichment have already spent budget. The
    # truncation tradeoff is documented at retry_delay_seconds (llm/base.py).
    # §14's stage-budget infrastructure is not built yet — these are flat
    # bounds, not deadlines derived from time already spent. [TUNE]
    PLANNER_RETRY_MAX_DELAY_SECONDS: float = 4.0
    PLANNER_RETRY_SKIP_ABOVE_SECONDS: float = 8.0
    PROPOSER_RETRY_MAX_DELAY_SECONDS: float = 3.0
    PROPOSER_RETRY_SKIP_ABOVE_SECONDS: float = 6.0
    RESPONDER_RETRY_MAX_DELAY_SECONDS: float = 3.0
    RESPONDER_RETRY_SKIP_ABOVE_SECONDS: float = 6.0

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

    # Optional per-role fallback provider+model (OWNER-13). Empty — the default
    # — means no fallback at all: every role degrades exactly as it did before
    # the mechanism existed. When set, BOTH halves must be set and the provider
    # must be a name registered in app/llm/roles.py; anything else aborts
    # startup rather than sitting there as a fallback that can never fire.
    #
    # The fallback is tried once, after the primary has exhausted its retry on a
    # provider outage (429/5xx/transport) — never on unparseable output, which
    # is a prompt/model-contract failure a different model can just as easily
    # make worse. The profile role is the one exception to that split: its
    # retry loop is blind, so its fallback follows any two failed attempts
    # (see services/profile_service.py). Which model belongs in any of these is
    # a bakeoff question that needs the §15 fallback-activation telemetry
    # first, so they all ship unset.
    PLANNER_FALLBACK_PROVIDER: str = ""
    PLANNER_FALLBACK_MODEL: str = ""
    PROPOSER_FALLBACK_PROVIDER: str = ""
    PROPOSER_FALLBACK_MODEL: str = ""
    PROFILE_FALLBACK_PROVIDER: str = ""
    PROFILE_FALLBACK_MODEL: str = ""
    RESPONDER_FALLBACK_PROVIDER: str = ""
    RESPONDER_FALLBACK_MODEL: str = ""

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
    # MusicBrainz asks for a contactable User-Agent. Set a real contact in
    # .env; the default stays impersonal so a fork does not inherit someone
    # else's address as its own contact.
    MUSICBRAINZ_USER_AGENT: str = "Sonora/0.1 (+set MUSICBRAINZ_USER_AGENT)"
    # Auto-start the musicbrainz-docker stack on backend startup (best-effort).
    MUSICBRAINZ_AUTOSTART: bool = True
    # Override path to the cloned musicbrainz-docker repository (must contain
    # docker-compose.yml + compose/publishing-db-port.yml).
    MUSICBRAINZ_DOCKER_REPO: str = ""

    # §12 top-up lane (OWNER-5: behind a config flag, default OFF; a quality
    # pilot gates enablement. OWNER-6: the lane itself is deferred to its own
    # block — enabling this before it exists logs a warning and proceeds
    # normally).
    TOPUP_LANE_ENABLED: bool = False

    # Enrichment cascade (spec §9). Per-provider budgets default to each
    # client's own transport timeout; a breach skips that source, never the
    # candidate. TTL: older cached records are still served, then refreshed
    # off the hot path. [TUNE]
    ENRICH_TIMEOUT_MB: float = 10.0
    ENRICH_TIMEOUT_LASTFM: float = 3.0
    ENRICH_TIMEOUT_DEEZER: float = 8.0
    ENRICH_TIMEOUT_DISCOGS: float = 10.0
    ENRICH_CACHE_TTL_DAYS: int = 30
    # A cascade that filled no record field is cached on its own, much shorter
    # TTL. Storing it under the 30-day TTL would let one bad run (MB pool down,
    # every source timing out) disable genre/country gating for those tracks for
    # a month; not storing it at all would re-cascade a genuinely unknown track
    # on every request. The short TTL buys the second protection without paying
    # the first's cost. [TUNE]
    ENRICH_EMPTY_CACHE_TTL_HOURS: int = 12

    model_config = {
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "extra": "ignore",
    }


@lru_cache
def get_settings() -> Settings:
    return Settings()
