import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.profile import router as profile_router
from app.database import create_tables


@asynccontextmanager
async def lifespan(_: FastAPI):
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

_BASE = Path(__file__).parent
app.mount("/static", StaticFiles(directory=_BASE / "static"), name="static")


@app.get("/")
async def index():
    return FileResponse(_BASE / "templates" / "index.html")


@app.get("/profile")
async def profile_page():
    return FileResponse(_BASE / "templates" / "profile.html")
