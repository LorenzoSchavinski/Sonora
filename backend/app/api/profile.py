import json
import logging
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.identity import find_profile_id, get_profile_id, get_user_id
from app.catalog.search.providers import enabled_providers
from app.database import get_db
from app.llm.base import LLMMessage
from app.llm.fallback_telemetry import record_fallback
from app.llm.prompts.profile_prompt import (
    build_playlist_profile_prompt,
    build_profile_generation_prompt,
)
from app.llm.roles import get_fallback_llm_for_role, get_llm_for_role
from app.models.profile import Language, UserProfile
from app.services import profile_service
from app.services.memory_service import MemoryService
from app.services.playlist_import_service import (
    PlaylistImportError,
    PlaylistProviderError,
    deduplicate_tracks,
    extract_tracks_from_playlist,
    format_tracks_for_prompt,
)
from app.services.profile_diff import TASTE_LISTS
from app.services.profile_display import shown_display_text
from app.services.profile_rewrite import rewrite_if_due, rewrite_response_fields
from app.services.profile_service import ProfileConflictError, ProfileEditOutcome
from app.services.proposal_service import ProposalService, pending_fields
from app.services.request_telemetry import RequestRecord, persisting
from app.services.taste_lists import normalize_list, unknown_terms

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/profile", tags=["profile"])

# Fixed reply for a profile-role LLM failure: the provider error text stays in
# the log, never in the response body.
_PROFILE_LLM_FAILED = "Profile generation failed. Try again in a moment."
_PLAYLIST_UNREACHABLE = "Could not load that playlist. Try again in a moment."
_DATABASE_UNAVAILABLE = "Service temporarily unavailable. Try again in a moment."
_INTERNAL_FAILURE = "Internal server error."

_PROFILE_TEMPERATURE = 0.2
_PROFILE_MAX_TOKENS = 4000


PreferredCatalog = Literal["deezer", "itunes", "youtube", "spotify"]


def _serialize(profile: UserProfile) -> dict:
    try:
        taste_features = json.loads(profile.taste_features) if profile.taste_features else {}
    except ValueError:
        taste_features = {}
    return {
        "profile_text": profile.profile_text,
        "display_text": shown_display_text(profile),
        "taste_features": taste_features,
        "profile_version": profile.profile_version,
        "preferred_catalog": profile.preferred_catalog,
        "language": profile.language,
    }


def _database_failure(exc: SQLAlchemyError) -> HTTPException:
    logger.warning("profile database unavailable: %s", type(exc).__name__)
    return HTTPException(status_code=503, detail=_DATABASE_UNAVAILABLE)


def _version_conflict(profile_id: object) -> HTTPException:
    """The 409 every router answers a ProfileConflictError with."""
    logger.warning("profile version conflict for %s", profile_id)
    return HTTPException(
        status_code=409,
        detail={"code": "version_conflict", "message": "Profile was updated elsewhere."},
    )


def _unknown_terms(terms: list[str]) -> HTTPException:
    """The 422 every router answers off-vocabulary genres or instruments with."""
    return HTTPException(
        status_code=422,
        detail={
            "code": "unknown_terms",
            "message": "Some genres or instruments are not in the vocabulary.",
            "terms": terms,
        },
    )


def _internal_failure(exc: Exception) -> HTTPException:
    logger.exception("profile request failed: %s", type(exc).__name__)
    return HTTPException(status_code=500, detail=_INTERNAL_FAILURE)


async def _refuse_pending_proposal(db: AsyncSession, profile_id: int | None) -> None:
    """409 while a proposal awaits the user: a profile write would bump the
    version it was prepared against and leave its confirm to CAS-fail."""
    if profile_id is None:
        return
    try:
        pending = await ProposalService(db).pending(profile_id)
        if pending is None:
            return
        profile = await db.get(UserProfile, profile_id)
    except SQLAlchemyError as exc:
        raise _database_failure(exc) from exc
    raise HTTPException(
        status_code=409, detail={"pending_proposal": await pending_fields(pending, profile)}
    )


async def _generate_profile(
    messages: list[LLMMessage], source: Literal["text", "playlist"]
) -> dict:
    """Profile generation on the primary provider, then one attempt on the role's
    configured fallback. A 502 means neither answered."""
    try:
        llm = get_llm_for_role("profile")
        return await llm.generate_json(
            messages, temperature=_PROFILE_TEMPERATURE, max_tokens=_PROFILE_MAX_TOKENS
        )
    except Exception as exc:
        logger.exception("profile generation from %s failed", source)
        primary_failure = exc

    try:
        # Acquisition inside the guard: a fallback naming a keyless provider
        # fails like the outage it is.
        llm = get_fallback_llm_for_role("profile")
        if llm is not None:
            record_fallback("profile")
            logger.warning("profile generation falling back to its secondary provider")
            return await llm.generate_json(
                messages, temperature=_PROFILE_TEMPERATURE, max_tokens=_PROFILE_MAX_TOKENS
            )
    except Exception as exc:
        logger.warning("profile fallback provider failed: %s", exc)
    raise HTTPException(status_code=502, detail=_PROFILE_LLM_FAILED) from primary_failure


class TextProfileRequest(BaseModel):
    description: str = Field(..., min_length=1)
    language: Language = "en"


class PlaylistProfileRequest(BaseModel):
    url: str = Field(..., min_length=1)
    language: Language = "en"


class EditProfileRequest(BaseModel):
    display_text: str | None = Field(None, min_length=1)
    preferred_catalog: PreferredCatalog | None = None
    language: Language | None = None
    genres: list[str] | None = None
    instruments: list[str] | None = None
    artists_core: list[str] | None = None
    avoid: list[str] | None = None
    # The version the lists were edited against; required with any list.
    expected_version: int | None = None

    @field_validator(*TASTE_LISTS)
    @classmethod
    def _normalize_terms(cls, value: list[str] | None) -> list[str] | None:
        return None if value is None else normalize_list(value)

    @property
    def lists(self) -> dict[str, list[str]]:
        """The taste lists the edit names; an omitted list stays as it is."""
        return self.model_dump(include=set(TASTE_LISTS), exclude_none=True)


@router.post("/generate-from-text")
async def generate_from_text(
    payload: TextProfileRequest,
    user_id: str = Depends(get_user_id),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Generate a taste profile from a free-text description."""
    # These routes emit no telemetry row, but they hold the same no_persist
    # switch the pipeline writes under, so every commit site checks it.
    record = RequestRecord()
    profile_id = await find_profile_id(user_id, db)
    await _refuse_pending_proposal(db, profile_id)
    messages = build_profile_generation_prompt(payload.description)
    data = await _generate_profile(messages, "text")

    try:
        profile = await profile_service.save_profile(
            db, user_id, data, language=payload.language
        )
        if persisting(record):
            await db.commit()
    except HTTPException:
        raise
    except ProfileConflictError as exc:
        raise _version_conflict(profile_id) from exc
    except SQLAlchemyError as exc:
        raise _database_failure(exc) from exc
    except Exception as exc:
        raise _internal_failure(exc) from exc
    return _serialize(profile)


@router.post("/generate-from-playlist")
async def generate_from_playlist(
    payload: PlaylistProfileRequest,
    user_id: str = Depends(get_user_id),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Generate a taste profile from a public Spotify or YouTube Music playlist URL."""
    record = RequestRecord()
    if not payload.url.strip():
        raise HTTPException(status_code=400, detail="URL required")
    profile_id = await find_profile_id(user_id, db)
    await _refuse_pending_proposal(db, profile_id)
    try:
        tracks, truncated, source = await extract_tracks_from_playlist(payload.url)
    except PlaylistProviderError as exc:
        logger.warning("playlist provider failed: %s", type(exc).__name__)
        raise HTTPException(status_code=502, detail=_PLAYLIST_UNREACHABLE) from exc
    except PlaylistImportError as e:
        logger.exception("track extraction failed")
        raise HTTPException(status_code=400, detail=e.user_message)
    except httpx.HTTPError as exc:
        logger.warning("playlist provider failed: %s", type(exc).__name__)
        raise HTTPException(status_code=502, detail=_PLAYLIST_UNREACHABLE) from exc
    except Exception as exc:
        logger.exception("track extraction failed")
        raise HTTPException(status_code=500, detail=_INTERNAL_FAILURE) from exc

    tracks = deduplicate_tracks(tracks)
    if len(tracks) < 3:
        raise HTTPException(status_code=400, detail="Playlist too short. At least 3 tracks required.")

    tracks_text = format_tracks_for_prompt(tracks)
    messages = build_playlist_profile_prompt(tracks_text)
    data = await _generate_profile(messages, "playlist")

    # One commit covers both writes: a failed seen-tracks insert must not leave
    # a committed profile whose source playlist is fully recommendable.
    try:
        # The playlist's own catalog becomes the playback preference.
        profile = await profile_service.save_profile(
            db, user_id, data, language=payload.language, preferred_catalog=source
        )
        # The imported playlist counts as already heard.
        await MemoryService(db).add_seen_tracks(profile.id, tracks, source="playlist_import")
        if persisting(record):
            await db.commit()
    except HTTPException:
        raise
    except ProfileConflictError as exc:
        raise _version_conflict(profile_id) from exc
    except SQLAlchemyError as exc:
        raise _database_failure(exc) from exc
    except Exception as exc:
        raise _internal_failure(exc) from exc
    return _serialize(profile) | {"truncated": truncated}


@router.get("/me")
async def get_me(
    profile_id: int = Depends(get_profile_id),
    db: AsyncSession = Depends(get_db),
) -> dict:
    try:
        profile = await db.get(UserProfile, profile_id)
        # A client resuming mid-proposal needs the question and the chat it was
        # asked in; every other route only refuses while one is open.
        pending = await ProposalService(db).pending(profile_id)
        shown = (
            None
            if pending is None
            else await pending_fields(pending, profile) | {"status": pending.status}
        )
    except SQLAlchemyError as exc:
        raise _database_failure(exc) from exc
    except Exception as exc:
        raise _internal_failure(exc) from exc
    return _serialize(profile) | {"pending_proposal": shown}


@router.post("/edit")
async def edit_profile(
    payload: EditProfileRequest,
    profile_id: int = Depends(get_profile_id),
    db: AsyncSession = Depends(get_db),
) -> dict:
    lists = payload.lists
    if (
        payload.display_text is None
        and payload.preferred_catalog is None
        and payload.language is None
        and not lists
    ):
        raise HTTPException(status_code=400, detail="Nothing to update.")
    await _refuse_pending_proposal(db, profile_id)

    if lists and payload.expected_version is None:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "expected_version_required",
                "message": "List edits must carry the profile_version they were made against.",
            },
        )
    if (
        payload.preferred_catalog is not None
        and payload.preferred_catalog not in enabled_providers()
    ):
        raise HTTPException(
            status_code=422,
            detail={
                "code": "catalog_disabled",
                "message": f"Catalog {payload.preferred_catalog} is not enabled.",
            },
        )
    terms = unknown_terms(lists.get("genres", ()), lists.get("instruments", ()))
    if terms:
        raise _unknown_terms(terms)

    record = RequestRecord()
    outcome = ProfileEditOutcome()
    rewrite = None
    try:
        if payload.display_text is not None or lists:
            profile = await profile_service.update_from_edit(
                db,
                profile_id,
                payload.display_text,
                record,
                preferred_catalog=payload.preferred_catalog,
                language=payload.language,
                lists=lists,
                expected_version=payload.expected_version,
                outcome=outcome,
            )
        else:
            profile = await profile_service.update_preferences(
                db,
                profile_id,
                record,
                outcome,
                preferred_catalog=payload.preferred_catalog,
                language=payload.language,
            )
        if profile is None:
            raise HTTPException(status_code=404, detail="No profile for this user yet.")
        if outcome.applied is not None:
            # A hand-written edit counts toward the rewrite window exactly as an
            # accepted chat proposal does.
            await ProposalService(db).record_applied(
                profile_id,
                kind="edit",
                status="accepted",
                values=outcome.applied.values,
                expected_version=outcome.applied.expected_version,
                summary="\n".join(outcome.applied.diff.lines()),
                diff=outcome.applied.diff,
            )
            rewrite = await rewrite_if_due(db, profile_id, record)
        # Profile row, recorded addition and any rewrite land together or not at all.
        if persisting(record):
            await db.commit()
    except HTTPException:
        raise
    except ProfileConflictError as exc:
        raise _version_conflict(profile_id) from exc
    except SQLAlchemyError as exc:
        raise _database_failure(exc) from exc
    except Exception as exc:
        raise _internal_failure(exc) from exc

    return _serialize(profile) | {
        "edit_status": outcome.status,
        "degraded": outcome.degraded,
    } | rewrite_response_fields(rewrite)
