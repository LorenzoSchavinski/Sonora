import logging

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.llm import get_llm_provider
from app.llm.prompts.profile_prompt import (
    build_playlist_profile_prompt,
    build_profile_generation_prompt,
)
from app.services.playlist_import_service import (
    extract_tracks_from_playlist,
    format_tracks_for_prompt,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/profile", tags=["profile"])


class TextProfileRequest(BaseModel):
    description: str = Field(..., min_length=1)


class PlaylistProfileRequest(BaseModel):
    url: str = Field(..., min_length=1)


@router.post("/generate-from-text")
async def generate_from_text(payload: TextProfileRequest) -> dict:
    """Generate a taste profile from a free-text description."""
    messages = build_profile_generation_prompt(payload.description)
    try:
        llm = get_llm_provider(phase="profile")
        return await llm.generate_json(messages, temperature=0.2, max_tokens=3072)
    except ValueError as e:
        # Raised by get_llm_provider when no key is configured.
        logger.exception("profile generation from text failed")
        raise HTTPException(status_code=400, detail=f"{type(e).__name__}: {e}")
    except Exception as e:
        logger.exception("profile generation from text failed")
        raise HTTPException(status_code=400, detail=f"{type(e).__name__}: {e}")


@router.post("/generate-from-playlist")
async def generate_from_playlist(payload: PlaylistProfileRequest) -> dict:
    """Generate a taste profile from a public Spotify or YouTube Music playlist URL."""
    if not payload.url.strip():
        raise HTTPException(status_code=400, detail="URL required")
    try:
        tracks = await extract_tracks_from_playlist(payload.url)
    except ValueError as e:
        logger.exception("track extraction failed")
        raise HTTPException(status_code=400, detail=f"{type(e).__name__}: {e}")
    except Exception as e:
        logger.exception("track extraction failed")
        raise HTTPException(status_code=400, detail=f"{type(e).__name__}: {e}")

    if len(tracks) < 3:
        raise HTTPException(status_code=400, detail="Playlist muito curta. Precisa de pelo menos 3 musicas.")

    tracks_text = format_tracks_for_prompt(tracks)
    messages = build_playlist_profile_prompt(tracks_text)

    try:
        llm = get_llm_provider(phase="profile")
        return await llm.generate_json(messages, temperature=0.2, max_tokens=3072)
    except Exception as e:
        logger.exception("profile generation from playlist failed")
        raise HTTPException(status_code=400, detail=f"{type(e).__name__}: {e}")
