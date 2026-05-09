from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pathlib import Path
from app.api.profile import router as profile_router

app = FastAPI(title="Sonora Profile Demo")
app.include_router(profile_router, prefix="/api")

_BASE = Path(__file__).parent
app.mount("/static", StaticFiles(directory=_BASE / "static"), name="static")


@app.get("/")
async def index():
    return FileResponse(_BASE / "templates" / "index.html")
