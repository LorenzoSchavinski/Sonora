import logging
from collections.abc import Awaitable
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.identity import get_profile_id
from app.database import get_db
from app.models.feedback import Feedback
from app.services.profile_rewrite import (
    next_verdict_fields,
    rewrite_if_due,
    rewrite_response_fields,
)
from app.services.request_telemetry import RequestRecord, persisting
from app.services.track_feedback import apply_track_feedback, apply_verdict_by_id

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/feedback", tags=["feedback"])

_DATABASE_UNAVAILABLE = "Service temporarily unavailable. Try again in a moment."


class FeedbackRequest(BaseModel):
    # The chat the track was shown in: a verdict names a card in a transcript,
    # and the same track can sit in several.
    conversation_id: int
    source: str
    source_id: str
    sentiment: Literal["positive", "negative"]
    comment: str | None = None


class VerdictRequest(BaseModel):
    sentiment: Literal["positive", "negative"]


async def _settle(
    db: AsyncSession,
    profile_id: int,
    write: Awaitable[Feedback | None],
    *,
    announce_next: bool,
) -> dict:
    """Run the verdict write, any profile rewrite it triggers, and one commit.
    With announce_next, also whether the following verdict will rewrite."""
    record = RequestRecord()
    try:
        feedback = await write
        # A row that is not this caller's to judge is 404, whatever the reason.
        if feedback is None:
            raise HTTPException(status_code=404, detail="No such recommendation for this session.")

        # Inline, so a rewrite this verdict triggers shares the single commit below.
        outcome = await rewrite_if_due(db, profile_id, record)
        next_verdict = await next_verdict_fields(db, profile_id) if announce_next else {}
        if persisting(record):
            await db.commit()
    except SQLAlchemyError as exc:
        logger.warning("feedback database unavailable: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail=_DATABASE_UNAVAILABLE) from exc

    return {
        "id": feedback.id,
        "recommendation_id": feedback.recommendation_id,
        "sentiment": feedback.sentiment,
    } | rewrite_response_fields(outcome) | next_verdict


@router.post("")
async def submit_feedback(
    payload: FeedbackRequest,
    profile_id: int = Depends(get_profile_id),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Attach a verdict to that chat's newest recommendation of the track."""
    return await _settle(
        db,
        profile_id,
        apply_track_feedback(
            db,
            profile_id,
            payload.conversation_id,
            source=payload.source,
            source_id=payload.source_id,
            sentiment=payload.sentiment,
            comment=payload.comment,
        ),
        announce_next=False,
    )


@router.put("/{recommendation_id}")
async def set_verdict(
    recommendation_id: int,
    payload: VerdictRequest,
    profile_id: int = Depends(get_profile_id),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Set the verdict on one recommendation row, as the library names it."""
    return await _settle(
        db,
        profile_id,
        apply_verdict_by_id(db, profile_id, recommendation_id, payload.sentiment),
        announce_next=True,
    )
