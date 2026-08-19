import subprocess
import sys
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")

from fastapi import Depends, FastAPI, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.profile import get_session_id, router as profile_router
from app.api.recommendations import router as recommendations_router
from app.catalog import mb_lookup
from app.config import get_settings
from app.database import create_tables, get_db
from app.llm.roles import fallback_assignment
from app.logging_config import configure_logging
from app.services import profile_service


def _credentials_check() -> None:
    s = get_settings()
    # Required: at least one legacy LLM provider key, plus both v2 role
    # providers (groq for planner, google-ai-studio/gemini for
    # proposer/profile/responder per app/llm/roles.py's default assignment).
    required: list[tuple[str, bool]] = [
        ("sambanova-1", bool(s.SAMBANOVA_API_KEY_1)),
        ("sambanova-2", bool(s.SAMBANOVA_API_KEY_2)),
        ("sambanova-3", bool(s.SAMBANOVA_API_KEY_3)),
        ("huggingface", bool(s.HUGGINGFACE_API_KEY)),
        ("nvidia", bool(s.NVIDIA_API_KEY)),
        ("groq", bool(s.GROQ_API_KEY)),
        ("google-ai-studio", bool(s.GOOGLE_AI_STUDIO_API_KEY)),
    ]
    # Optional: gap-fill enrichers, informational only, never blocking.
    optional: list[tuple[str, bool]] = [
        ("discogs", bool(s.DISCOGS_TOKEN)),
        ("lastfm", bool(s.LASTFM_API_KEY)),
        ("spotify", bool(s.SPOTIFY_CLIENT_ID and s.SPOTIFY_CLIENT_SECRET)),
    ]
    lines = ["[startup] credentials check:"]
    for name, ok in required:
        lines.append(f"  {name}: {'ok' if ok else 'missing'}")
    for name, ok in optional:
        lines.append(f"  {name} (optional): {'ok' if ok else 'missing'}")
    print("\n".join(lines), flush=True)
    if not (s.SAMBANOVA_API_KEY_1 or s.SAMBANOVA_API_KEY_2 or s.SAMBANOVA_API_KEY_3
            or s.HUGGINGFACE_API_KEY or s.NVIDIA_API_KEY):
        print(
            "[startup] WARNING: no LLM provider keys configured — "
            "recommendation endpoint will fail",
            flush=True,
        )
    if not s.GROQ_API_KEY:
        print(
            "[startup] WARNING: GROQ_API_KEY missing — v2 planner role has no "
            "provider, the v2 recommendation path will fail",
            flush=True,
        )
    if not s.GOOGLE_AI_STUDIO_API_KEY:
        print(
            "[startup] WARNING: GOOGLE_AI_STUDIO_API_KEY missing — v2 proposer/"
            "profile/responder roles have no provider, the v2 recommendation "
            "path will fail",
            flush=True,
        )
    _print_role_assignment()


def _print_role_assignment() -> None:
    """Resolved role→provider→model for the v2 pipeline (llm/roles.py /
    config.py are the source of truth), so a glance at startup output
    confirms which providers/models the v2 path will actually call.
    No keys/secrets in this output.

    Also the point where an unusable <ROLE>_FALLBACK_* pair is caught:
    fallback_assignment raises on a half-configured or unregistered fallback,
    which aborts startup rather than leaving a fallback that can never fire to
    be discovered during the outage it exists for (OWNER-13)."""
    s = get_settings()
    assignment = {
        "planner": (s.PLANNER_PROVIDER, s.PLANNER_MODEL),
        "proposer": (s.PROPOSER_PROVIDER, s.PROPOSER_MODEL),
        "profile": (s.PROFILE_PROVIDER, s.PROFILE_MODEL),
        "responder": (s.RESPONDER_PROVIDER, s.RESPONDER_MODEL),
    }
    lines = ["[startup] v2 role assignment:"]
    for role, (provider, model) in assignment.items():
        lines.append(f"  {role}: {provider}/{model}")
        if role == "profile":
            continue  # no fallback by design — see FallbackRole in llm/roles.py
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
async def lifespan(_: FastAPI):
    configure_logging()
    _credentials_check()
    _autostart_musicbrainz()
    await create_tables()
    yield


app = FastAPI(title="Sonora Profile Demo", lifespan=lifespan)


@app.middleware("http")
async def session_middleware(request: Request, call_next):
    sid = request.cookies.get("sonora_session")
    if not sid:
        sid = str(uuid.uuid4())
    request.state.session_id = sid
    response = await call_next(request)
    response.set_cookie(
        "sonora_session",
        sid,
        httponly=True,
        samesite="lax",
        max_age=60 * 60 * 24 * 30,
    )
    return response


app.include_router(profile_router, prefix="/api")
app.include_router(recommendations_router, prefix="/api")

_BASE = Path(__file__).parent
app.mount("/static", StaticFiles(directory=_BASE / "static"), name="static")


@app.get("/")
async def index(
    session_id: str = Depends(get_session_id),
    db: AsyncSession = Depends(get_db),
):
    
    profile = await profile_service.get_profile(db, session_id)
    if profile is None:
        return RedirectResponse(url="/generate", status_code=302)
    return FileResponse(_BASE / "templates" / "chat.html")


@app.get("/generate")
async def generate_page():
    return FileResponse(_BASE / "templates" / "index.html")


@app.get("/profile")
async def profile_page():
    return FileResponse(_BASE / "templates" / "profile.html")


@app.get("/health")
async def health():
    s = get_settings()
    return {
        "musicbrainz": mb_lookup.pool_status(),
        "llm_roles": {
            "planner": {"provider": s.PLANNER_PROVIDER, "model": s.PLANNER_MODEL},
            "proposer": {"provider": s.PROPOSER_PROVIDER, "model": s.PROPOSER_MODEL},
            "profile": {"provider": s.PROFILE_PROVIDER, "model": s.PROFILE_MODEL},
            "responder": {"provider": s.RESPONDER_PROVIDER, "model": s.RESPONDER_MODEL},
        },
    }
