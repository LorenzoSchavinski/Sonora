import logging
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.identity import find_profile_id, get_profile_id, get_user_id
from app.catalog.search.providers import enabled_providers
from app.database import get_db
from app.models.profile import Language, UserProfile
from app.services import profile_service
from app.services.generation_jobs import get_configured_generation_jobs
from app.services.profile_diff import TASTE_LISTS
from app.services.profile_rewrite import rewrite_if_due, rewrite_response_fields
from app.services.profile_service import (
    ProfileConflictError,
    ProfileEditOutcome,
    serialize_profile,
)
from app.services.proposal_service import ProposalService, pending_fields
from app.services.request_telemetry import RequestRecord, persisting
from app.services.taste_lists import normalize_list, unknown_terms

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/profile", tags=["profile"])

_DATABASE_UNAVAILABLE = "Service temporarily unavailable. Try again in a moment."
_INTERNAL_FAILURE = "Internal server error."


PreferredCatalog = Literal["deezer", "itunes", "youtube", "spotify"]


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


@router.post("/generate-from-text", status_code=202)
async def generate_from_text(
    payload: TextProfileRequest,
    user_id: str = Depends(get_user_id),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Queue a taste profile generated from a free-text description."""
    try:
        await _refuse_pending_proposal(db, await find_profile_id(user_id, db))
        job_id = await get_configured_generation_jobs().submit(
            user_id, "text", payload.model_dump()
        )
    except SQLAlchemyError as exc:
        raise _database_failure(exc) from exc
    return {"job_id": job_id}


@router.post("/generate-from-playlist", status_code=202)
async def generate_from_playlist(
    payload: PlaylistProfileRequest,
    user_id: str = Depends(get_user_id),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Queue a taste profile generated from a public playlist URL."""
    if not payload.url.strip():
        raise HTTPException(status_code=400, detail="URL required")
    try:
        await _refuse_pending_proposal(db, await find_profile_id(user_id, db))
        job_id = await get_configured_generation_jobs().submit(
            user_id, "playlist", payload.model_dump()
        )
    except SQLAlchemyError as exc:
        raise _database_failure(exc) from exc
    return {"job_id": job_id}


@router.get("/jobs/{job_id}")
async def get_generation_job(
    job_id: str,
    user_id: str = Depends(get_user_id),
) -> dict:
    """One generation job's progress, then its profile or its coded failure."""
    try:
        job = await get_configured_generation_jobs().get_owned(user_id, job_id)
    except SQLAlchemyError as exc:
        raise _database_failure(exc) from exc
    if job is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "no_job", "message": "No such generation job."},
        )
    return {
        "status": job.status,
        "source": job.source,
        "stage": job.stage,
        "done": job.done,
        "total": job.total,
        "profile": job.result,
        "error": job.error,
    }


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
    return serialize_profile(profile) | {"pending_proposal": shown}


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

    return serialize_profile(profile) | {
        "edit_status": outcome.status,
        "degraded": outcome.degraded,
    } | rewrite_response_fields(rewrite)
