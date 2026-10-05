import logging
import subprocess
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.auth import router as auth_router
from app.api.conversations import router as conversations_router
from app.api.feedback import router as feedback_router
from app.api.library import router as library_router
from app.api.profile import router as profile_router
from app.api.profile_confirm import router as profile_confirm_router
from app.api.recommendations import router as recommendations_router
from app.catalog import mb_lookup
from app.catalog.enrichment_v2 import drain_refreshes
from app.config import get_settings
from app.database import SessionLocal, engine, schema_readiness
from app.llm.roles import (
    fallback_assignment,
    provider_key_configured,
    role_assignment,
    validate_primary_assignment,
)
from app.logging_config import configure_logging
from app.services import auth_service
from app.services.generation_jobs import (
    GenerationJobs,
    configure_generation_jobs,
    generate_profile,
)
from app.services.persistence_handler import persist_response_job
from app.services.persistence_outbox import (
    PersistenceOutbox,
    configure_outbox,
    get_configured_outbox,
    sanitize_error_text,
)
from app.services.request_telemetry import emit_persistence_job


logger = logging.getLogger(__name__)


def _credentials_check() -> None:
    s = get_settings()
    # Required: the credential of every provider a configured role uses, primary
    # and fallback alike, so a missing key is named here instead of mid-request.
    providers: dict[str, list[str]] = {}
    for role, (provider, _model) in role_assignment().items():
        providers.setdefault(provider, []).append(role)
        fallback = fallback_assignment(role)
        if fallback is not None:
            providers.setdefault(fallback[0], []).append(f"{role} fallback")
    required = {
        provider: provider_key_configured(provider) for provider in providers
    }
    # Optional: gap-fill enrichers, informational only, never blocking.
    optional: list[tuple[str, bool]] = [
        ("discogs", bool(s.DISCOGS_TOKEN)),
        ("lastfm", bool(s.LASTFM_API_KEY)),
        ("spotify", bool(s.SPOTIFY_CLIENT_ID and s.SPOTIFY_CLIENT_SECRET)),
    ]
    # Legacy: no configured role calls these, so their keys are neither required
    # nor acted on; listed so a stale .env is recognisable at a glance.
    legacy: list[tuple[str, bool]] = [
        ("sambanova-1", bool(s.SAMBANOVA_API_KEY_1)),
        ("sambanova-2", bool(s.SAMBANOVA_API_KEY_2)),
        ("sambanova-3", bool(s.SAMBANOVA_API_KEY_3)),
        ("huggingface", bool(s.HUGGINGFACE_API_KEY)),
        ("nvidia", bool(s.NVIDIA_API_KEY)),
    ]
    lines = ["[startup] credentials check:"]
    for provider, ok in required.items():
        lines.append(
            f"  {provider} (roles: {', '.join(providers[provider])}): "
            f"{'ok' if ok else 'missing'}"
        )
    for name, ok in optional:
        lines.append(f"  {name} (optional): {'ok' if ok else 'missing'}")
    for name, ok in legacy:
        lines.append(
            f"  {name} (unused legacy provider key): {'present' if ok else 'absent'}"
        )
    print("\n".join(lines), flush=True)
    for provider, ok in required.items():
        if not ok:
            print(
                f"[startup] WARNING: no API key for provider {provider!r} — "
                f"the {', '.join(providers[provider])} role(s) have no usable "
                "provider, the v2 recommendation path will fail",
                flush=True,
            )
    _print_role_assignment()


def _print_role_assignment() -> None:
    """Print the resolved role→provider→model, no keys or secrets.

    Also where an unusable <ROLE>_FALLBACK_* pair aborts startup.
    """
    lines = ["[startup] v2 role assignment:"]
    for role, (provider, model) in role_assignment().items():
        lines.append(f"  {role}: {provider}/{model}")
        fallback = fallback_assignment(role)
        lines.append(
            f"    fallback: {fallback[0]}/{fallback[1]}" if fallback
            else "    fallback: none"
        )
    print("\n".join(lines), flush=True)


def _autostart_musicbrainz() -> None:
    settings = get_settings()
    if not settings.MUSICBRAINZ_AUTOSTART:
        print("[mb-autostart] skipped: MUSICBRAINZ_AUTOSTART is disabled", flush=True)
        return
    if not settings.MUSICBRAINZ_DOCKER_REPO:
        print("[mb-autostart] skipped: no MUSICBRAINZ_DOCKER_REPO configured", flush=True)
        return
    repo = Path(settings.MUSICBRAINZ_DOCKER_REPO)
    if not repo.exists():
        print(f"[mb-autostart] skipped: repo path not found ({repo})", flush=True)
        return
    # Best-effort: never let docker errors or absence of the CLI block API startup.
    try:
        result = subprocess.run(
            ["docker", "compose", "up", "-d"],
            cwd=str(repo),
            timeout=60,
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            print("[mb-autostart] docker compose up -d ok", flush=True)
        else:
            print(
                f"[mb-autostart] docker compose up -d failed (rc={result.returncode}): "
                f"{(result.stderr or '').strip()[:200]}",
                flush=True,
            )
    except FileNotFoundError:
        print("[mb-autostart] skipped: docker not available on PATH", flush=True)
    except subprocess.TimeoutExpired:
        print("[mb-autostart] timed out after 60s, continuing", flush=True)
    except Exception as exc:
        print(f"[mb-autostart] error: {exc!r}", flush=True)


@asynccontextmanager
async def lifespan(application: FastAPI):
    configure_logging()
    schema = await schema_readiness()
    if not schema.get("ready"):
        raise RuntimeError(str(schema.get("detail") or "database schema is not ready"))
    for role in role_assignment():
        validate_primary_assignment(role)
    _credentials_check()
    _autostart_musicbrainz()

    outbox = PersistenceOutbox(SessionLocal, persist_response_job, emit_persistence_job)
    configure_outbox(outbox)
    application.state.persistence_outbox = outbox
    generation_jobs = GenerationJobs(SessionLocal, generate_profile)
    configure_generation_jobs(generation_jobs)
    try:
        # start() recovers interrupted jobs (running -> queued) before the
        # worker's first iteration, so both startup states drain immediately.
        await outbox.start()
        # A generation left unfinished by a dead process is marked interrupted,
        # so its client stops polling and can start a new one.
        await generation_jobs.start()
        yield
    finally:
        first_shutdown_failure: str | None = None
        try:
            await outbox.stop(timeout=get_settings().PERSISTENCE_DRAIN_TIMEOUT_SECONDS)
        except BaseException as exc:
            first_shutdown_failure = sanitize_error_text(exc) or type(exc).__name__
        try:
            await generation_jobs.stop()
        except BaseException as exc:
            if first_shutdown_failure is None:
                first_shutdown_failure = sanitize_error_text(exc) or type(exc).__name__
        try:
            await drain_refreshes()
        except BaseException as exc:
            if first_shutdown_failure is None:
                first_shutdown_failure = sanitize_error_text(exc) or type(exc).__name__
        try:
            await mb_lookup.close_pool()
        except BaseException as exc:
            if first_shutdown_failure is None:
                first_shutdown_failure = sanitize_error_text(exc) or type(exc).__name__
        configure_outbox(None)
        configure_generation_jobs(None)
        application.state.persistence_outbox = None
        try:
            await engine.dispose()
        except BaseException as exc:
            if first_shutdown_failure is None:
                first_shutdown_failure = sanitize_error_text(exc) or type(exc).__name__
        if first_shutdown_failure is not None:
            raise RuntimeError(first_shutdown_failure) from None


app = FastAPI(title="Sonora Profile Demo", lifespan=lifespan)


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    """Annotates the request with the bearer token's user; routes enforce."""
    header = request.headers.get("authorization", "")
    token = header[7:].strip() if header[:7].lower() == "bearer " else None
    request.state.token = token
    request.state.user_id = None
    if token:
        async with SessionLocal() as db:
            request.state.user_id = await auth_service.resolve(db, token)
    return await call_next(request)


app.include_router(auth_router, prefix="/api")
app.include_router(profile_router, prefix="/api")
app.include_router(profile_confirm_router, prefix="/api")
app.include_router(recommendations_router, prefix="/api")
app.include_router(feedback_router, prefix="/api")
app.include_router(conversations_router, prefix="/api")
app.include_router(library_router, prefix="/api")

_BASE = Path(__file__).parent
app.mount("/static", StaticFiles(directory=_BASE / "static"), name="static")


@app.get("/")
async def index():
    return FileResponse(_BASE / "templates" / "chat.html")


@app.get("/generate")
async def generate_page():
    return FileResponse(_BASE / "templates" / "index.html")


@app.get("/profile")
async def profile_page():
    return FileResponse(_BASE / "templates" / "profile.html")


@app.get("/health")
async def health():
    try:
        schema = dict(await schema_readiness())
    except Exception as exc:
        logger.warning("schema health unavailable: %s", type(exc).__name__)
        schema = {
            "ready": False,
            "status": "unavailable",
            "revision": None,
            "detail": sanitize_error_text(exc),
        }
    if "detail" in schema:
        detail = schema["detail"]
        schema["detail"] = (
            None if detail is None else sanitize_error_text(str(detail))
        )

    try:
        outbox = get_configured_outbox()
        worker_state = outbox.worker_state
        queue = await outbox.queue_health()
        oldest_age = None
        if queue.oldest_queued is not None:
            oldest_age = round(
                max(
                    0.0,
                    (
                        datetime.now(timezone.utc) - queue.oldest_queued
                    ).total_seconds(),
                ),
                3,
            )
        persistence = {
            "worker": sanitize_error_text(worker_state) or "unavailable",
            "queue": {
                "queued": queue.queued,
                "running": queue.running,
                "succeeded": queue.succeeded,
                "failed": queue.failed,
                "oldest_queued_age_seconds": oldest_age,
                "last_error": sanitize_error_text(queue.last_error),
            },
        }
    except Exception as exc:
        logger.warning("persistence health unavailable: %s", type(exc).__name__)
        persistence = {
            "worker": "unavailable",
            "queue": None,
        }
    payload = {
        "schema": schema,
        "musicbrainz": mb_lookup.pool_status(),
        "llm_roles": {
            role: {"provider": provider, "model": model}
            for role, (provider, model) in role_assignment().items()
        },
        "persistence": persistence,
    }
    # Only the schema gate decides the status code: requests still enqueue
    # durably while the outbox worker is down, so its state is body content.
    ready = bool(schema.get("ready"))
    return JSONResponse(content=payload, status_code=200 if ready else 503)
