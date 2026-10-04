import json
import logging

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.identity import get_profile_id
from app.database import get_db
from app.models.conversation import Conversation, Message
from app.models.feedback import Feedback
from app.models.profile import UserProfile
from app.models.profile_proposal import ProfileProposal
from app.models.recommendation import Recommendation
from app.services import conversation_service
from app.services.profile_display import shown_diffs
from app.services.proposal_service import proposal_fields, stored_diff
from app.utc_time import as_utc

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/conversations", tags=["conversations"])

_DATABASE_UNAVAILABLE = "Service temporarily unavailable. Try again in a moment."


def _database_failure(exc: SQLAlchemyError) -> HTTPException:
    logger.warning("conversations database unavailable: %s", type(exc).__name__)
    return HTTPException(status_code=503, detail=_DATABASE_UNAVAILABLE)


def _summary(conversation: Conversation) -> dict:
    return {
        "id": conversation.id,
        "title": conversation.title,
        "updated_at": as_utc(conversation.updated_at),
    }


def _track(recommendation: Recommendation, verdict: str | None) -> dict:
    """A stored row in the recommend response's item shape. The enrichment fields
    no row keeps (styles, tags, instruments, country, bpm) are absent."""
    return {
        "id": f"{recommendation.source}:{recommendation.source_id}",
        "title": recommendation.title,
        "artist": recommendation.artist,
        "album": recommendation.album,
        "cover_url": recommendation.cover_url,
        "preview_url": recommendation.preview_url,
        "external_url": recommendation.external_url,
        "source": recommendation.source,
        "source_id": recommendation.source_id,
        "genres": json.loads(recommendation.genres),
        "reason": recommendation.explanation,
        "verdict": verdict,
    }


async def _tracks_by_message(
    db: AsyncSession, profile_id: int, message_ids: list[int]
) -> dict[int, list[dict]]:
    if not message_ids:
        return {}
    # One verdict per (recommendation, profile), so the join cannot fan out.
    result = await db.execute(
        select(Recommendation, Feedback.sentiment)
        .outerjoin(
            Feedback,
            (Feedback.recommendation_id == Recommendation.id)
            & (Feedback.profile_id == profile_id),
        )
        .where(Recommendation.message_id.in_(message_ids))
        .order_by(Recommendation.id)
    )
    tracks: dict[int, list[dict]] = {}
    for row, verdict in result.all():
        tracks.setdefault(row.message_id, []).append(_track(row, verdict))
    return tracks


async def _proposals_by_id(
    db: AsyncSession, profile_id: int, proposal_ids: list[int]
) -> dict[int, dict]:
    """The announced proposals as the client renders them, each diff in the
    profile's language and carrying the verdict it ended on."""
    if not proposal_ids:
        return {}
    profile = await db.get(UserProfile, profile_id)
    result = await db.execute(
        select(ProfileProposal).where(ProfileProposal.id.in_(proposal_ids))
    )
    rows = list(result.scalars().all())
    shown = await shown_diffs(profile, [stored_diff(row) for row in rows])
    return {
        row.id: proposal_fields(row, profile, diff) | {"status": row.status}
        for row, diff in zip(rows, shown)
    }


@router.post("")
async def create_conversation(
    profile_id: int = Depends(get_profile_id),
    db: AsyncSession = Depends(get_db),
) -> dict:
    try:
        conversation = await conversation_service.create_or_reuse_draft(db, profile_id)
        await db.commit()
    except SQLAlchemyError as exc:
        raise _database_failure(exc) from exc
    return _summary(conversation)


@router.get("")
async def list_conversations(
    profile_id: int = Depends(get_profile_id),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    try:
        conversations = await conversation_service.list_conversations(db, profile_id)
    except SQLAlchemyError as exc:
        raise _database_failure(exc) from exc
    return [_summary(conversation) for conversation in conversations]


@router.get("/{conversation_id}")
async def get_conversation(
    conversation_id: int,
    profile_id: int = Depends(get_profile_id),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """The transcript: every message with the tracks and the proposal it carried."""
    try:
        conversation = await conversation_service.get_owned(db, profile_id, conversation_id)
        result = await db.execute(
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.created_at, Message.id)
        )
        messages = list(result.scalars().all())
        tracks = await _tracks_by_message(
            db, profile_id, [message.id for message in messages]
        )
        proposals = await _proposals_by_id(
            db,
            profile_id,
            [
                message.proposal_id
                for message in messages
                if message.proposal_id is not None
            ],
        )
    except SQLAlchemyError as exc:
        raise _database_failure(exc) from exc
    return {
        "id": conversation.id,
        "title": conversation.title,
        "messages": [
            {
                "id": message.id,
                "role": message.role,
                "content": message.content,
                "created_at": as_utc(message.created_at),
                "recommendations": tracks.get(message.id, []),
                "proposal": proposals.get(message.proposal_id),
            }
            for message in messages
        ],
    }
