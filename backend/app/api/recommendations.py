import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.llm.fallback_telemetry import fallback_counts
from app.models.profile import UserProfile
from app.services import planner, profile_service, recommendation_service, responder
from app.services.constraints import ConflictOverride, build_constraints
from app.services.memory_service import MemoryService
from app.services.recommendation_service import QueryGenerationError
from app.services.request_telemetry import RequestRecord, persisting
from app.services.responder import ResponderFailure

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


async def _reply(
    memory: MemoryService,
    db: AsyncSession,
    session_id: str,
    text: str,
    record: RequestRecord,
) -> dict:
    """Persist the assistant reply (no recommendation rows) and wrap it.

    §15 no_persist suppresses the write only: the listener still gets the reply,
    and the conversation the next run reads is left as it was."""
    if persisting(record):
        await memory.save_assistant_message(session_id, text)
        await db.commit()
    return _envelope(text)


async def _chitchat_text(
    message: str,
    memory: MemoryService,
    session_id: str,
    record: RequestRecord,
) -> str:
    """Responder in chitchat mode — the call carries the same §14 retry, budgeted
    backoff and provider fallback as the recommend modes, so only an exhausted
    chain degrades to the fixed greeting (spec §3.2)."""
    recent = await memory.get_recent_messages(session_id)
    # plan() already persisted this turn, so the tail of the history is the
    # message being answered — it belongs in the prompt only as the current one.
    if recent and recent[-1].role == "user" and recent[-1].content == message:
        recent = recent[:-1]
    try:
        # Timed here rather than around the whole helper: "responder" means the
        # LLM call everywhere else it is recorded, history reads excluded.
        with record.stage("responder"):
            return await responder.respond_chitchat(
                message, [(m.role, m.content) for m in recent], record
            )
    except ResponderFailure as exc:
        logger.warning("chitchat responder failed: %s", exc)
        # §15: the listener gets a fixed greeting instead of a written reply.
        record.degraded = True
        return CHITCHAT_FALLBACK_EN


@router.post("")
async def recommend(
    payload: RecommendationsRequest,
    session_id: str = Depends(get_session_id),
    db: AsyncSession = Depends(get_db),
) -> dict:
    # §15: created before the profile lookup, since that lookup can fail on its
    # own — a request the campaign would otherwise never see at all. Threaded
    # down for the planned path below and dropped unemitted on the legacy one.
    record = RequestRecord()
    try:
        profile = await profile_service.get_profile(db, session_id)
    except BaseException as exc:
        record.failed(exc)
        record.emit()
        raise
    if profile is None:
        # §15: nothing ran, but a measurement cohort pointed at a session with
        # no profile would otherwise produce no rows at all — the failure mode
        # hardest to notice overnight. One row saying exactly that.
        record.outcome = "no_profile"
        record.emit()
        raise HTTPException(status_code=404, detail="No profile for this session yet.")

    message = payload.message.strip() if payload.message else None
    if not message:
        message = None

    try:
        # No message means nothing to interpret: profile-driven recommend,
        # planner skipped (and no user message to persist). Deliberately not
        # instrumented: this is the dying legacy path and §15 excludes it, so
        # the record above is discarded rather than emitted.
        if message is None:
            return await recommendation_service.generate_recommendations(
                profile, None, payload.limit, session_id, db
            )

        # §15: the record is threaded down, so the planner and constraint-builder
        # stages land on the same one. Emitted in the `finally` rather than at
        # any single exit: every planner action owes a measurement row — the
        # contradictory-intent cohort is answered by the conflict override and
        # would otherwise be invisible — and this is the one place that
        # guarantees exactly one row per request.
        try:
            return await _planned_reply(
                message, profile, payload.limit, session_id, db, record
            )
        except BaseException as exc:
            # A turn that crashed or was cancelled emits a row like any other;
            # without this it would be counted as a completed one, with partial
            # timings and a funnel that stops wherever the pipeline died.
            record.failed(exc)
            raise
        finally:
            record.emit()
    except QueryGenerationError as e:
        raise HTTPException(status_code=502, detail=f"Query LLM unavailable: {e}") from e
    except Exception as e:
        logger.exception("recommendation generation failed")
        raise HTTPException(status_code=400, detail=f"{type(e).__name__}: {e}")


async def _planned_reply(
    message: str,
    profile: UserProfile,
    limit: int | None,
    session_id: str,
    db: AsyncSession,
    record: RequestRecord,
) -> dict:
    """The message-carrying route: plan, then either the v2 pipeline or the
    deterministic §3.2 action reply."""
    with record.stage("planner"):
        decision = await planner.plan(session_id, message, db, record)
    memory = MemoryService(db)

    if decision.action == "recommend":
        with record.stage("constraint_builder"):
            constraints = await build_constraints(decision, session_id, memory, record)
        # §6.1: the builder's conflict override is authoritative — same
        # ask_followup envelope/persist path as the planner's own, and no later
        # stage un-overrides it, so the §15 row records the answered action
        # rather than the planner's `recommend`.
        if isinstance(constraints, ConflictOverride):
            record.planner_action = "ask_followup"
            record.conflict_override = constraints.reason
            return await _reply(
                memory, db, session_id, constraints.followup_question, record
            )
        return await recommendation_service.generate_recommendations(
            profile, message, limit, session_id, db,
            plan=decision, constraints=constraints, record=record,
        )

    if decision.action == "ask_followup":
        question = decision.followup_question or planner.FALLBACK_FOLLOWUP_EN
        return await _reply(memory, db, session_id, question, record)

    if decision.action == "update_profile":
        summary = decision.feedback_summary or message
        # Its own LLM call (the profile role) plus a commit — a stage of this
        # turn like any other, and one §14 will have to budget.
        with record.stage("profile_update"):
            updated = await profile_service.update_from_feedback(
                db, session_id, summary, message, record
            )
        # §15 `llm_fallback_<role>`: the recommend path folds these in at
        # `_finish_v2`, which this action never reaches. Without it a profile
        # role that only ever falls back here has no activation telemetry, and
        # OWNER-13's fallback models are picked from exactly that.
        record.funnel.update(fallback_counts())
        if updated:
            text = PROFILE_CONFIRMATION_EN.format(summary=summary)
        else:
            # §15: the rewrite failed and the profile is untouched (§3.2) — the
            # turn ends "ok" for the request and degraded for the pipeline.
            record.degraded = True
            text = PROFILE_APOLOGY_EN
        return await _reply(memory, db, session_id, text, record)

    # chitchat — a planner outage arrives as this action with a marker;
    # answer with the honest apology, never a generated reply (spec §3.1).
    if decision.fallback_reason == "provider_error":
        return await _reply(memory, db, session_id, planner.OUTAGE_APOLOGY_EN, record)
    text = await _chitchat_text(message, memory, session_id, record)
    return await _reply(memory, db, session_id, text, record)
