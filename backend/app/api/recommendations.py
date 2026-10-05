import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace

import httpx
from fastapi import APIRouter, Depends, HTTPException
from openai import APIError
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.profile import _version_conflict
from app.api.identity import get_profile_id
from app.catalog.mb_lookup import MusicBrainzUnavailable
from app.database import get_db
from app.llm.fallback_telemetry import drain_counts
from app.models.conversation import Conversation
from app.models.profile import UserProfile
from app.services import (
    conversation_service,
    planner,
    profile_service,
    recommendation_service,
    responder,
    turn_progress,
)
from app.services.constraints import ConflictOverride, build_constraints
from app.services.constraints.pending_conflict import confirms, take
from app.services.fuzzy_genre import genres_overlap
from app.services.memory_service import MemoryService, RecentRecommendation
from app.services.planner import PlanDecision
from app.services.proposer import ProposerFailure
from app.services.profile_display import shown_diff
from app.services.profile_rewrite import (
    RewriteOutcome,
    rewrite_if_due,
    rewrite_response_fields,
)
from app.services.profile_service import ProfileConflictError
from app.services.proposal_service import ProposalService, pending_fields, proposal_fields
from app.services.reply_text import text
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

_PROVIDER_FAILURE = "Recommendation provider unavailable. Try again in a moment."
_DATABASE_FAILURE = "Service temporarily unavailable. Try again in a moment."
_INTERNAL_FAILURE = "Internal server error."


class RecommendationsRequest(BaseModel):
    conversation_id: int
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


def _envelope(summary: str, conversation_id: int, message_id: int | None) -> dict:
    """The recommend response shape with no items, for every other action."""
    return {
        "items": [],
        "summary": summary,
        "source_counts": {},
        "conversation_id": conversation_id,
        "message_id": message_id,
    }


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
    db: AsyncSession,
    conversation: Conversation,
    profile_id: int,
    summary: str,
    record: RequestRecord,
    *,
    user_message: str,
    proposal_id: int | None = None,
    outbox=None,
) -> dict:
    """Write the turn into the transcript and wrap the reply.

    no_persist suppresses the write only; the listener still gets the reply.
    """
    _fold_request_counters(record)
    record.set_response_delivery([])
    message_id = (
        await conversation_service.record_turn(
            db, conversation, user_message, summary, proposal_id=proposal_id
        )
        if persisting(record)
        else None
    )
    try:
        await _run_persistence_enqueue(
            record,
            lambda: record.finalize(
                profile_id=profile_id,
                db=db,
                persistence_payload={
                    "kind": "assistant_response",
                    "conversation_id": conversation.id,
                    "message_id": message_id,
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
    return _envelope(summary, conversation.id, message_id)


async def _chitchat_text(
    message: str,
    memory: MemoryService,
    profile_id: int,
    conversation_id: int,
    record: RequestRecord,
    language: str,
) -> str:
    """Responder in chitchat mode.

    Same retry, backoff and fallback chain as the recommend modes.
    """
    recent = await memory.get_recent_messages(profile_id, conversation_id)
    # A turn that died after writing its question left the transcript ending on
    # that message; it belongs in the prompt only as the current one.
    if recent and recent[-1].role == "user" and recent[-1].content == message:
        recent = recent[:-1]
    try:
        # Timed here, not around the helper: "responder" means the LLM call
        # everywhere else it is recorded, history reads excluded.
        with record.stage("responder"):
            return await responder.respond_chitchat(
                message, [(m.role, m.content) for m in recent], record, language=language
            )
    except ResponderFailure as exc:
        logger.warning("chitchat responder failed: %s", exc)
        # The listener gets a fixed greeting instead of a written reply.
        record.degraded = True
        return text("chitchat_fallback", language)


async def _save_failed_user_message(
    message: str,
    conversation: Conversation,
    db: AsyncSession,
    record: RequestRecord,
) -> None:
    """Keep a failed turn's user message in the transcript without inventing a
    reply. Nothing to write once the turn already recorded itself."""
    if (
        not persisting(record)
        or _record_response_status(record) != "not_delivered"
        or _record_persistence_state(record) != "not_started"
    ):
        return
    try:
        await MemoryService(db).save_user_message(conversation.id, message)
        conversation_service.set_title_if_empty(conversation, message)
        conversation_service.touch(conversation)
        await db.commit()
    except SQLAlchemyError:
        # The turn already failed; the database it failed on cannot keep its
        # question either.
        await db.rollback()
        logger.warning("failed turn user message could not be written")


@router.post("")
async def recommend(
    payload: RecommendationsRequest,
    profile_id: int = Depends(get_profile_id),
    db: AsyncSession = Depends(get_db),
) -> dict:
    # Created before the profile lookup, which can fail on its own, and threaded
    # down so every path lands its stages on the same record.
    record = RequestRecord()
    message = payload.message
    try:
        with record.stage("profile_load"):
            profile = await db.get(UserProfile, profile_id)
            # Read here, before the planner, so a blocked turn costs no LLM call.
            pending = (
                None if profile is None else await ProposalService(db).pending(profile_id)
            )
            conversation = (
                None
                if profile is None
                else await conversation_service.get_owned(
                    db, profile_id, payload.conversation_id
                )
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
        record.emit()
        logger.warning("initial profile lookup failed: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail=_DATABASE_FAILURE) from exc
    except BaseException as exc:
        record.failed(exc)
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
            detail={"pending_proposal": await pending_fields(pending, profile)},
        )

    record.on_stage = lambda name: turn_progress.advance(
        profile_id, payload.conversation_id, name
    )
    try:
        # Emitted in the `finally`, not at any single exit: every planner action
        # owes exactly one row.
        try:
            return await _planned_reply(
                message, payload.limit, profile_id, db, record, profile, conversation
            )
        except BaseException as exc:
            # A turn that crashed or was cancelled emits a row like any other;
            # without this it would count as completed, with partial timings.
            record.failed(exc)
            if not isinstance(exc, asyncio.CancelledError):
                await _save_failed_user_message(message, conversation, db, record)
            raise
        finally:
            turn_progress.end(profile_id, payload.conversation_id)
            # Per-request LLM tallies live in request-scoped ContextVars; folded
            # here, where every exit passes once. Absolute counts cannot double.
            _fold_request_counters(record)
            record.emit()
    except HTTPException:
        raise
    except asyncio.CancelledError:
        raise
    except ProfileConflictError as exc:
        raise _version_conflict(profile_id) from exc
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


@router.get("/progress")
async def progress(
    conversation_id: int,
    profile_id: int = Depends(get_profile_id),
) -> dict:
    """The public step of the chat's running turn; null when none is running."""
    return {"stage": turn_progress.current(profile_id, conversation_id)}


def _confirmed_avoid(
    profile_id: int,
    conversation_id: int,
    message: str,
    decision: PlanDecision,
    record: RequestRecord,
) -> tuple[PlanDecision, str | None]:
    """The avoid term the listener just said yes to, with the turn made a recommend
    carrying it: a bare "sim" gives the planner no cue to flag."""
    term = take(profile_id, conversation_id)
    if term is None or not confirms(message):
        return decision, None
    wanted = decision.flags.genres_wanted
    if not any(genres_overlap(genre, term) for genre in wanted.values):
        wanted = replace(wanted, values=[*wanted.values, term])
    decision = replace(
        decision, action="recommend", followup_question=None, feedback_summary=None,
        flags=replace(decision.flags, genres_wanted=wanted),
    )
    record.planner_action = "recommend"
    record.conflict_override = "avoid_confirmed"
    return decision, term


async def _recommend(
    decision: PlanDecision,
    message: str,
    limit: int | None,
    profile_id: int,
    db: AsyncSession,
    record: RequestRecord,
    conversation: Conversation,
    preferred_catalog: str,
    language: str,
    lifted_avoid: str | None,
) -> dict:
    """Constraint builder, then the v2 pipeline, for a planned recommend."""
    memory = MemoryService(db)
    with record.stage("constraint_builder"):
        constraints = await build_constraints(
            decision, profile_id, memory, record,
            conversation_id=conversation.id,
            language=language, lifted_avoid=lifted_avoid,
        )
    # The builder's conflict override is authoritative: same ask_followup
    # envelope and persist path, and telemetry records the answered action.
    if isinstance(constraints, ConflictOverride):
        record.planner_action = "ask_followup"
        record.conflict_override = constraints.reason
        return await _reply(
            db,
            conversation,
            profile_id,
            constraints.followup_question,
            record,
            user_message=message,
        )
    return await recommendation_service.generate_recommendations(
        message, limit, profile_id, db, conversation,
        plan=decision, constraints=constraints, record=record,
        preferred_catalog=preferred_catalog, language=language,
    )


async def _apply_track_verdicts(
    decision: PlanDecision,
    recent: Sequence[RecentRecommendation],
    profile_id: int,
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
        await memory.record_feedback(profile_id, recommendation.id, sentiment)
    with record.stage("profile_rewrite"):
        outcome = await rewrite_if_due(db, profile_id, record)
    if persisting(record):
        # Committed before the reply is generated: the reply's own enqueue rolls
        # back on failure, and the verdict must survive that.
        await db.commit()
    return outcome


async def _planned_reply(
    message: str,
    limit: int | None,
    profile_id: int,
    db: AsyncSession,
    record: RequestRecord,
    profile: UserProfile,
    conversation: Conversation,
) -> dict:
    """The message-carrying route: plan, then the pipeline or a fixed reply."""
    preferred_catalog, language = profile.preferred_catalog, profile.language
    memory = MemoryService(db)
    with record.stage("planner"):
        # A session whose newest job hasn't durably succeeded has a pool too
        # stale to number verdicts against; a failing check counts the same way.
        try:
            outbox = get_bound_outbox(db) or get_configured_outbox()
            unsettled = await outbox.last_job_unsettled(profile_id)
        except (PersistenceEnqueueError, SQLAlchemyError) as exc:
            logger.warning(
                "persistence outbox check failed for session %s (%s); "
                "withholding the recommendation pool",
                profile_id, type(exc).__name__,
            )
            unsettled = True
        if unsettled:
            logger.info(
                "withholding recommendation pool for session %s: newest "
                "persistence job unsettled",
                profile_id,
            )
            recent = ()
        else:
            recent = await memory.recent_recommendations(
                profile_id, conversation.id, RECENT_RECOMMENDATIONS_LIMIT
            )
        decision = await planner.plan(
            profile_id, conversation.id, message, db, record,
            recent_recommendations=recent_labels(recent),
        )
    decision, lifted_avoid = _confirmed_avoid(
        profile_id, conversation.id, message, decision, record
    )
    # A verdict rides along whatever the turn asked for, so it lands before the
    # action branch and its result travels on every reply.
    rewrite_fields = rewrite_response_fields(
        await _apply_track_verdicts(decision, recent, profile_id, db, record)
    )

    if decision.action == "recommend":
        reply = await _recommend(
            decision, message, limit, profile_id, db, record, conversation,
            preferred_catalog, language, lifted_avoid,
        )
        return reply | rewrite_fields

    if decision.action == "ask_followup":
        question = decision.followup_question or text("fallback_followup", language)
        reply = await _reply(
            db,
            conversation,
            profile_id,
            question,
            record,
            user_message=message,
        )
        return reply | rewrite_fields

    if decision.action == "update_profile":
        # Held as a proposal; nothing reaches the profile until the user confirms.
        with record.stage("profile_update"):
            updated = await profile_service.update_from_feedback(
                db, profile_id, message, record
            )
        if updated is None:
            # Profile untouched: ok for the request, degraded for the pipeline.
            record.degraded = True
        if updated is None or updated.is_noop:
            reply = await _reply(
                db,
                conversation,
                profile_id,
                text("profile_apology" if updated is None else "profile_nothing_new", language),
                record,
                user_message=message,
            )
            return reply | rewrite_fields
        shown = await shown_diff(profile, updated.diff)
        proposal = await ProposalService(db).propose(
            profile_id,
            updated,
            kind="chat",
            summary="\n".join(shown.lines()),
            conversation_id=conversation.id,
        )
        # The reply's own transcript write commits the proposal with it, so the
        # message announcing it can carry its id.
        reply = await _reply(
            db,
            conversation,
            profile_id,
            text("profile_proposal", language).format(summary=proposal.summary),
            record,
            user_message=message,
            proposal_id=proposal.id,
        )
        return reply | {"proposal": proposal_fields(proposal, profile, shown)} | rewrite_fields

    # chitchat — a planner outage arrives as this action with a marker; answer
    # with the honest apology, never a generated reply.
    if decision.fallback_reason == "provider_error":
        record.outcome = "error"
        record.error = "planner_provider_outage"
        reply = await _reply(
            db,
            conversation,
            profile_id,
            text("outage_apology", language),
            record,
            user_message=message,
        )
        return reply | rewrite_fields
    chitchat = await _chitchat_text(
        message, memory, profile_id, conversation.id, record, language
    )
    reply = await _reply(
        db,
        conversation,
        profile_id,
        chitchat,
        record,
        user_message=message,
    )
    return reply | rewrite_fields
