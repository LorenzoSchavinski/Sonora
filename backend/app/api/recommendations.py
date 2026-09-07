import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence

import httpx
from fastapi import APIRouter, Depends, HTTPException
from openai import APIError
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.session import get_session_id
from app.catalog.mb_lookup import MusicBrainzUnavailable
from app.database import get_db
from app.llm.fallback_telemetry import drain_counts
from app.models.profile import UserProfile
from app.services import planner, profile_service, recommendation_service, responder
from app.services.constraints import ConflictOverride, build_constraints
from app.services.memory_service import MemoryService, RecentRecommendation
from app.services.planner import PlanDecision
from app.services.proposer import ProposerFailure
from app.services.profile_rewrite import (
    RewriteOutcome,
    rewrite_if_due,
    rewrite_response_fields,
)
from app.services.profile_service import (
    ProfileConflictError,
    ProfileUpdate,
    _NO_CHANGES,
    _diff_display_text,
)
from app.services.proposal_service import ProposalService
from app.services.request_telemetry import RequestRecord, persisting
from app.services.persistence_outbox import (
    PersistenceEnqueueError,
    get_bound_outbox,
    get_configured_outbox,
)
from app.services.responder import ResponderFailure
from app.services.track_feedback import (
    RECENT_RECOMMENDATIONS_LIMIT,
    match_recent,
    recent_labels,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/recommendations", tags=["recommendations"])

# Fixed reply templates for non-recommend actions. Deterministic fallbacks are
# English; generated replies mirror the user's language.
PROFILE_PROPOSAL_EN = (
    "Here's the profile change I'd make:\n{summary}\n"
    "Accept it to apply, or reject it to keep your profile as it is."
)
PROFILE_APOLOGY_EN = (
    "I couldn't update your profile right now. Could you try again in a moment?"
)
CHITCHAT_FALLBACK_EN = "Hi! Tell me what you'd like to listen to and I'll recommend something."
_PROVIDER_FAILURE = "Recommendation provider unavailable. Try again in a moment."
_DATABASE_FAILURE = "Service temporarily unavailable. Try again in a moment."
_INTERNAL_FAILURE = "Internal server error."
_PROFILE_CONFLICT = "Profile was updated elsewhere."


class RecommendationsRequest(BaseModel):
    message: str
    limit: int | None = Field(None)

    @field_validator("message")
    @classmethod
    def _message_has_content(cls, value: str) -> str:
        # Pydantic's `str` accepts a blank string, but a turn with nothing to
        # interpret is a client error. Returned as sent: this is what persists.
        if not value.strip():
            raise ValueError("message must not be blank")
        return value


def _envelope(summary: str) -> dict:
    """The recommend response shape with no items, for every other action."""
    return {"items": [], "summary": summary, "source_counts": {}}


def _record_response_status(record: RequestRecord) -> str:
    delivery = getattr(record, "response_delivery", None)
    if isinstance(delivery, dict):
        status = delivery.get("status")
        if isinstance(status, str):
            return status
    return "not_delivered"


def _record_persistence_state(record: RequestRecord) -> str:
    state = getattr(record, "persistence_state", "not_started")
    return state if isinstance(state, str) else "not_started"


def _fold_request_counters(record: RequestRecord) -> None:
    drain = getattr(record, "drain_llm_counts", None)
    if callable(drain):
        drain()
        return
    counts = drain_counts()
    funnel = getattr(record, "funnel", None)
    if isinstance(funnel, dict):
        funnel.update(counts)


async def _run_persistence_enqueue(
    record: RequestRecord,
    operation: Callable[[], Awaitable[object]],
) -> None:
    if not persisting(record):
        await operation()
        return
    with record.stage("persist"):
        await operation()


async def _reply(
    memory: MemoryService,
    db: AsyncSession,
    session_id: str,
    text: str,
    record: RequestRecord,
    *,
    user_message: str | None = None,
    outbox=None,
) -> dict:
    """Persist the assistant reply (no recommendation rows) and wrap it.

    no_persist suppresses the write only; the listener still gets the reply.
    """
    _fold_request_counters(record)
    record.set_response_delivery([])
    try:
        await _run_persistence_enqueue(
            record,
            lambda: record.finalize(
                session_id=session_id,
                db=db,
                persistence_payload={
                    "kind": "assistant_response",
                    **(
                        {"user_message": {"content": user_message}}
                        if user_message is not None
                        else {}
                    ),
                    "assistant_message": {"content": text},
                    "recommendations": [],
                },
                outbox=outbox,
            ),
        )
    except PersistenceEnqueueError:
        # The reply was already computed; only its durable save failed, so the
        # listener still gets the answer. Never 503 for a save failure.
        logger.error(
            "durable persistence enqueue failed; returning computed reply "
            "(request_id=%s)",
            record.request_id,
        )
    return _envelope(text)


async def _chitchat_text(
    message: str,
    memory: MemoryService,
    session_id: str,
    record: RequestRecord,
) -> str:
    """Responder in chitchat mode.

    Same retry, backoff and fallback chain as the recommend modes.
    """
    recent = await memory.get_recent_messages(session_id)
    # plan() already persisted this turn, so the tail of the history is the
    # message being answered — it belongs in the prompt only as the current one.
    if recent and recent[-1].role == "user" and recent[-1].content == message:
        recent = recent[:-1]
    try:
        # Timed here, not around the helper: "responder" means the LLM call
        # everywhere else it is recorded, history reads excluded.
        with record.stage("responder"):
            return await responder.respond_chitchat(
                message, [(m.role, m.content) for m in recent], record
            )
    except ResponderFailure as exc:
        logger.warning("chitchat responder failed: %s", exc)
        # The listener gets a fixed greeting instead of a written reply.
        record.degraded = True
        return CHITCHAT_FALLBACK_EN


async def _enqueue_failed_user_message(
    message: str,
    session_id: str,
    db: AsyncSession,
    record: RequestRecord,
) -> None:
    """Keep a failed turn's user message durable without inventing a reply."""
    if (
        not message
        or _record_response_status(record) != "not_delivered"
        or _record_persistence_state(record) != "not_started"
    ):
        return
    finalize = getattr(record, "finalize", None)
    if not callable(finalize):
        return
    _fold_request_counters(record)
    try:
        await _run_persistence_enqueue(
            record,
            lambda: finalize(
                session_id=session_id,
                db=db,
                persistence_payload={
                    "kind": "user_message_only",
                    "user_message": {"content": message},
                    "recommendations": [],
                },
            ),
        )
    except PersistenceEnqueueError:
        logger.warning("failed turn user message could not be enqueued")


@router.post("")
async def recommend(
    payload: RecommendationsRequest,
    session_id: str = Depends(get_session_id),
    db: AsyncSession = Depends(get_db),
) -> dict:
    # Created before the profile lookup, which can fail on its own, and threaded
    # down so every path lands its stages on the same record.
    record = RequestRecord()
    message = payload.message
    try:
        with record.stage("profile_load"):
            profile = await profile_service.get_profile(db, session_id)
            # Read here, before the planner, so a blocked turn costs no LLM call.
            pending = (
                None if profile is None else await ProposalService(db).pending(session_id)
            )
    except HTTPException:
        record.emit()
        raise
    except asyncio.CancelledError as exc:
        record.failed(exc)
        record.emit()
        raise
    except SQLAlchemyError as exc:
        record.failed(exc)
        await _enqueue_failed_user_message(message, session_id, db, record)
        record.emit()
        logger.warning("initial profile lookup failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail=_DATABASE_FAILURE) from exc
    except BaseException as exc:
        record.failed(exc)
        await _enqueue_failed_user_message(message, session_id, db, record)
        record.emit()
        logger.exception("initial profile lookup failed")
        raise HTTPException(status_code=500, detail=_INTERNAL_FAILURE) from exc
    if profile is None:
        # Nothing ran, but a session with no profile would otherwise emit no
        # telemetry row at all — the failure mode hardest to notice.
        record.outcome = "no_profile"
        record.emit()
        raise HTTPException(status_code=404, detail="No profile for this session yet.")
    if pending is not None:
        # The app holds input until the proposal resolves; a turn that slips
        # through is refused, not planned.
        record.outcome = "skipped"
        record.emit()
        raise HTTPException(
            status_code=409,
            detail={"pending_proposal": {"id": pending.id, "summary": pending.summary}},
        )

    try:
        # Emitted in the `finally`, not at any single exit: every planner action
        # owes exactly one row.
        try:
            return await _planned_reply(
                message, payload.limit, session_id, db, record, profile
            )
        except BaseException as exc:
            # A turn that crashed or was cancelled emits a row like any other;
            # without this it would count as completed, with partial timings.
            record.failed(exc)
            if not isinstance(exc, asyncio.CancelledError):
                await _enqueue_failed_user_message(message, session_id, db, record)
            raise
        finally:
            # Per-request LLM tallies live in request-scoped ContextVars; folded
            # here, where every exit passes once. Absolute counts cannot double.
            _fold_request_counters(record)
            record.emit()
    except HTTPException:
        raise
    except asyncio.CancelledError:
        raise
    except ProfileConflictError as exc:
        raise HTTPException(status_code=409, detail=_PROFILE_CONFLICT) from exc
    except (
        ProposerFailure,
        ResponderFailure,
        MusicBrainzUnavailable,
        APIError,
        httpx.HTTPError,
        asyncio.TimeoutError,
    ) as exc:
        logger.warning("recommendation provider failed: %s", type(exc).__name__)
        raise HTTPException(status_code=502, detail=_PROVIDER_FAILURE) from exc
    except SQLAlchemyError as exc:
        # A locked or unreachable database is the service's failure, never the
        # client's. The response deliberately carries no driver detail.
        logger.warning("database unavailable: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail=_DATABASE_FAILURE) from exc
    except Exception as exc:
        logger.exception("recommendation generation failed")
        raise HTTPException(status_code=500, detail=_INTERNAL_FAILURE) from exc


async def _recommend(
    decision: PlanDecision,
    message: str,
    limit: int | None,
    session_id: str,
    db: AsyncSession,
    record: RequestRecord,
) -> dict:
    """Constraint builder, then the v2 pipeline, for a planned recommend."""
    memory = MemoryService(db)
    with record.stage("constraint_builder"):
        constraints = await build_constraints(decision, session_id, memory, record)
    # The builder's conflict override is authoritative: same ask_followup
    # envelope and persist path, and telemetry records the answered action.
    if isinstance(constraints, ConflictOverride):
        record.planner_action = "ask_followup"
        record.conflict_override = constraints.reason
        return await _reply(
            memory,
            db,
            session_id,
            constraints.followup_question,
            record,
            user_message=message,
        )
    return await recommendation_service.generate_recommendations(
        message, limit, session_id, db,
        plan=decision, constraints=constraints, record=record,
    )


def _proposal_summary(profile: UserProfile, update: ProfileUpdate, fallback: str) -> str:
    """What the user is asked to confirm: the display_text diff when the
    rewrite changed it, else the planner's reading of the statement."""
    new_display_text = dict(update.values).get("display_text")
    if isinstance(new_display_text, str):
        diff = _diff_display_text(profile.display_text or "", new_display_text)
        if diff != _NO_CHANGES:
            return diff
    return fallback


async def _apply_track_verdicts(
    decision: PlanDecision,
    recent: Sequence[RecentRecommendation],
    session_id: str,
    db: AsyncSession,
    record: RequestRecord,
) -> RewriteOutcome | None:
    """Write the turn's verdicts on already-recommended tracks, rewriting the
    profile when they fill its window."""
    matched = match_recent(decision.track_feedback, recent)
    if not matched:
        return None
    memory = MemoryService(db)
    for recommendation, sentiment in matched:
        await memory.record_feedback(session_id, recommendation.id, sentiment)
    outcome = await rewrite_if_due(db, session_id, record)
    if persisting(record):
        # Committed before the reply is generated: the reply's own enqueue rolls
        # back on failure, and the verdict must survive that.
        await db.commit()
    return outcome


async def _planned_reply(
    message: str,
    limit: int | None,
    session_id: str,
    db: AsyncSession,
    record: RequestRecord,
    profile: UserProfile,
) -> dict:
    """The message-carrying route: plan, then the pipeline or a fixed reply."""
    memory = MemoryService(db)
    with record.stage("planner"):
        # A session whose newest job hasn't durably succeeded has a pool too
        # stale to number verdicts against; a failing check counts the same way.
        try:
            outbox = get_bound_outbox(db) or get_configured_outbox()
            unsettled = await outbox.last_job_unsettled(session_id)
        except (PersistenceEnqueueError, SQLAlchemyError) as exc:
            logger.warning(
                "persistence outbox check failed for session %s (%s); "
                "withholding the recommendation pool",
                session_id, type(exc).__name__,
            )
            unsettled = True
        if unsettled:
            logger.info(
                "withholding recommendation pool for session %s: newest "
                "persistence job unsettled",
                session_id,
            )
            recent = ()
        else:
            recent = await memory.recent_recommendations(session_id, RECENT_RECOMMENDATIONS_LIMIT)
        decision = await planner.plan(
            session_id, message, db, record, recent_recommendations=recent_labels(recent)
        )
    # A verdict rides along whatever the turn asked for, so it lands before the
    # action branch and its result travels on every reply.
    rewrite_fields = rewrite_response_fields(
        await _apply_track_verdicts(decision, recent, session_id, db, record)
    )

    if decision.action == "recommend":
        reply = await _recommend(decision, message, limit, session_id, db, record)
        return reply | rewrite_fields

    if decision.action == "ask_followup":
        question = decision.followup_question or planner.FALLBACK_FOLLOWUP_EN
        reply = await _reply(
            memory,
            db,
            session_id,
            question,
            record,
            user_message=message,
        )
        return reply | rewrite_fields

    if decision.action == "update_profile":
        summary = decision.feedback_summary or message
        # Held as a proposal; nothing reaches the profile until the user confirms.
        with record.stage("profile_update"):
            updated = await profile_service.update_from_feedback(
                db, session_id, summary, message, record
            )
        if updated is None:
            # Profile untouched: ok for the request, degraded for the pipeline.
            record.degraded = True
            reply = await _reply(
                memory,
                db,
                session_id,
                PROFILE_APOLOGY_EN,
                record,
                user_message=message,
            )
            return reply | rewrite_fields
        proposal = await ProposalService(db).propose(
            session_id,
            updated,
            kind="chat",
            summary=_proposal_summary(profile, updated, summary),
        )
        if persisting(record):
            # Before the reply is enqueued: it announces a proposal the next turn
            # must already be able to read.
            await db.commit()
        reply = await _reply(
            memory,
            db,
            session_id,
            PROFILE_PROPOSAL_EN.format(summary=proposal.summary),
            record,
            user_message=message,
        )
        proposed = {"proposal": {"id": proposal.id, "summary": proposal.summary}}
        return reply | proposed | rewrite_fields

    # chitchat — a planner outage arrives as this action with a marker; answer
    # with the honest apology, never a generated reply.
    if decision.fallback_reason == "provider_error":
        record.outcome = "error"
        record.error = "planner_provider_outage"
        reply = await _reply(
            memory,
            db,
            session_id,
            planner.OUTAGE_APOLOGY_EN,
            record,
            user_message=message,
        )
        return reply | rewrite_fields
    text = await _chitchat_text(message, memory, session_id, record)
    reply = await _reply(
        memory,
        db,
        session_id,
        text,
        record,
        user_message=message,
    )
    return reply | rewrite_fields
