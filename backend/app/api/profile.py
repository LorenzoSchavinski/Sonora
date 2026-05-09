import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.llm import get_llm_provider
from app.llm.prompts.profile_prompt import (
    build_playlist_profile_prompt,
    build_profile_generation_prompt,
)
from app.models.profile import UserProfile
from app.services import profile_service
from app.services.playlist_import_service import (
    extract_tracks_from_playlist,
    format_tracks_for_prompt,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/profile", tags=["profile"])


def get_session_id(request: Request) -> str:
    return request.state.session_id


def _serialize(profile: UserProfile) -> dict:
    return {
        "profile_text": profile.profile_text,
        "display_text": profile.display_text,
        "taste_signature": json.loads(profile.taste_signature) if profile.taste_signature else {},
        "taste_features": json.loads(profile.taste_features) if profile.taste_features else {},
        "profile_version": profile.profile_version,
    }


class TextProfileRequest(BaseModel):
    description: str = Field(..., min_length=1)


class PlaylistProfileRequest(BaseModel):
    url: str = Field(..., min_length=1)


class EditProfileRequest(BaseModel):
    display_text: str = Field(..., min_length=1)


@router.post("/generate-from-text")
async def generate_from_text(
    payload: TextProfileRequest,
    session_id: str = Depends(get_session_id),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Generate a taste profile from a free-text description."""
    messages = build_profile_generation_prompt(payload.description)
    try:
        llm = get_llm_provider(phase="profile")
        data = await llm.generate_json(messages, temperature=0.2, max_tokens=3072)
    except ValueError as e:
        # Raised by get_llm_provider when no key is configured.
        logger.exception("profile generation from text failed")
        raise HTTPException(status_code=400, detail=f"{type(e).__name__}: {e}")
    except Exception as e:
        logger.exception("profile generation from text failed")
        raise HTTPException(status_code=400, detail=f"{type(e).__name__}: {e}")

    await profile_service.save_profile(db, session_id, data)
    return data


@router.post("/generate-from-playlist")
async def generate_from_playlist(
    payload: PlaylistProfileRequest,
    session_id: str = Depends(get_session_id),
    db: AsyncSession = Depends(get_db),
) -> dict:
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
        data = await llm.generate_json(messages, temperature=0.2, max_tokens=3072)
    except Exception as e:
        logger.exception("profile generation from playlist failed")
        raise HTTPException(status_code=400, detail=f"{type(e).__name__}: {e}")

    await profile_service.save_profile(db, session_id, data)
    return data


@router.get("/me")
async def get_me(
    session_id: str = Depends(get_session_id),
    db: AsyncSession = Depends(get_db),
) -> dict:
    profile = await profile_service.get_profile(db, session_id)
    if profile is None:
        raise HTTPException(status_code=404, detail="No profile for this session yet.")
    return _serialize(profile)


@router.post("/edit")
async def edit_profile(
    payload: EditProfileRequest,
    session_id: str = Depends(get_session_id),
    db: AsyncSession = Depends(get_db),
) -> dict:
    profile = await profile_service.update_from_edit(db, session_id, payload.display_text)
    if profile is None:
        raise HTTPException(status_code=404, detail="No profile for this session yet.")
    return _serialize(profile)
