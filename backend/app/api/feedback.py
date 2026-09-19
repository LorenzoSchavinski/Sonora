import logging
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.identity import get_profile_id
from app.database import get_db
from app.services.profile_rewrite import rewrite_if_due, rewrite_response_fields
from app.services.request_telemetry import RequestRecord, persisting
from app.services.track_feedback import apply_track_feedback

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


@router.post("")
async def submit_feedback(
    payload: FeedbackRequest,
    profile_id: int = Depends(get_profile_id),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Attach a verdict to that chat's newest recommendation of the track."""
    record = RequestRecord()
    try:
        feedback = await apply_track_feedback(
            db,
            profile_id,
            payload.conversation_id,
            source=payload.source,
            source_id=payload.source_id,
            sentiment=payload.sentiment,
            comment=payload.comment,
        )
        # Another profile's chat, another chat's track, and one never recommended
        # are all 404: none is this caller's to judge here.
        if feedback is None:
            raise HTTPException(status_code=404, detail="No such recommendation for this session.")

        # Inline, so a rewrite this verdict triggers shares the single commit below.
        outcome = await rewrite_if_due(db, profile_id, record)
        if persisting(record):
            await db.commit()
    except HTTPException:
        raise
    except SQLAlchemyError as exc:
        logger.warning("feedback database unavailable: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail=_DATABASE_UNAVAILABLE) from exc

    return {
        "id": feedback.id,
        "recommendation_id": feedback.recommendation_id,
        "sentiment": feedback.sentiment,
    } | rewrite_response_fields(outcome)
