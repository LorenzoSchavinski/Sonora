import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.llm.prompts.chitchat_prompt import build_chitchat_prompt
from app.llm.roles import get_llm_for_role
from app.services import planner, profile_service, recommendation_service
from app.services.constraints import ConflictOverride, build_constraints
from app.services.memory_service import MemoryService
from app.services.recommendation_service import QueryGenerationError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/recommendations", tags=["recommendations"])

# Fixed reply templates for non-recommend actions (spec §3.2). English per
# OWNER-7: deterministic fallbacks are English; LLM output mirrors the user.
PROFILE_CONFIRMATION_EN = "Noted! I've updated your profile: {summary}."
PROFILE_APOLOGY_EN = (
    "I couldn't update your profile right now. Could you try again in a moment?"
)
CHITCHAT_FALLBACK_EN = "Hi! Tell me what you'd like to listen to and I'll recommend something."


def get_session_id(request: Request) -> str:
    return request.state.session_id


class RecommendationsRequest(BaseModel):
    message: str | None = Field(None)
    limit: int | None = Field(None)


def _envelope(summary: str) -> dict:
    """The recommend response shape with no items — identical envelope for
    every non-recommend action."""
    return {"items": [], "summary": summary, "source_counts": {}}


async def _reply(memory: MemoryService, db: AsyncSession, session_id: str, text: str) -> dict:
    """Persist the assistant reply (no recommendation rows) and wrap it."""
    await memory.save_assistant_message(session_id, text)
    await db.commit()
    return _envelope(text)


async def _chitchat_text(message: str, memory: MemoryService, session_id: str) -> str:
    """Responder in chitchat mode; failure → fixed greeting (spec §3.2)."""
    recent = await memory.get_recent_messages(session_id)
    # plan() already persisted this turn, so the tail of the history is the
    # message being answered — it belongs in the prompt only as the current one.
    if recent and recent[-1].role == "user" and recent[-1].content == message:
        recent = recent[:-1]
    messages = build_chitchat_prompt(message, [(m.role, m.content) for m in recent])
    try:
        response = await get_llm_for_role("responder").generate(
            messages, temperature=0.7, max_tokens=256
        )
        return response.content.strip() or CHITCHAT_FALLBACK_EN
    except Exception as exc:
        logger.warning("chitchat responder failed: %s", exc)
        return CHITCHAT_FALLBACK_EN


@router.post("")
async def recommend(
    payload: RecommendationsRequest,
    session_id: str = Depends(get_session_id),
    db: AsyncSession = Depends(get_db),
) -> dict:
    profile = await profile_service.get_profile(db, session_id)
    if profile is None:
        raise HTTPException(status_code=404, detail="No profile for this session yet.")

    message = payload.message.strip() if payload.message else None
    if not message:
        message = None

    try:
        # No message means nothing to interpret: profile-driven recommend,
        # planner skipped (and no user message to persist).
        if message is None:
            return await recommendation_service.generate_recommendations(
                profile, None, payload.limit, session_id, db
            )

        decision = await planner.plan(session_id, message, db)
        memory = MemoryService(db)

        if decision.action == "recommend":
            constraints = await build_constraints(decision, session_id, memory)
            # §6.1: the builder's conflict override is authoritative — same
            # ask_followup envelope/persist path as the planner's own.
            if isinstance(constraints, ConflictOverride):
                return await _reply(memory, db, session_id, constraints.followup_question)
            return await recommendation_service.generate_recommendations(
                profile, message, payload.limit, session_id, db,
                plan=decision, constraints=constraints,
            )

        if decision.action == "ask_followup":
            question = decision.followup_question or planner.FALLBACK_FOLLOWUP_EN
            return await _reply(memory, db, session_id, question)

        if decision.action == "update_profile":
            summary = decision.feedback_summary or message
            updated = await profile_service.update_from_feedback(
                db, session_id, summary, message
            )
            text = (
                PROFILE_CONFIRMATION_EN.format(summary=summary)
                if updated
                else PROFILE_APOLOGY_EN
            )
            return await _reply(memory, db, session_id, text)

        # chitchat — a planner outage arrives as this action with a marker;
        # answer with the honest apology, never a generated reply (spec §3.1).
        if decision.fallback_reason == "provider_error":
            return await _reply(memory, db, session_id, planner.OUTAGE_APOLOGY_EN)
        text = await _chitchat_text(message, memory, session_id)
        return await _reply(memory, db, session_id, text)
    except QueryGenerationError as e:
        raise HTTPException(status_code=502, detail=f"Query LLM unavailable: {e}") from e
    except Exception as e:
        logger.exception("recommendation generation failed")
        raise HTTPException(status_code=400, detail=f"{type(e).__name__}: {e}")
