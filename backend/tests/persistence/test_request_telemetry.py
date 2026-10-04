"""One row per request, however the turn ends: the ok/error/cancelled outcomes,
a degraded turn that still answered through a failure path, and the
fallback-counter bookkeeping folding into that row's funnel exactly once.
"""
import asyncio

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import OperationalError

from app.api import recommendations
from app.config import Settings
from app.llm.fallback_telemetry import fallback_counts
from app.models.profile import UserProfile
from app.models.user import User
from app.services import (
    conversation_service,
    planner,
    recommendation_service,
    request_telemetry,
)
from app.services.persistence_handler import persist_response_job
from app.services.persistence_outbox import PersistenceOutbox
from app.services.planner import PlanDecision
from app.services.reply_text import text
from app.services.request_telemetry import RequestRecord

from tests._profile_helpers import ensure_user
from tests.persistence._telemetry_helpers import (
    constraints,
    fake_v2_stages,
    pipeline,
    rows,
    route,
)

# --- one row per request, whatever the planner decided -------------------------


@pytest.mark.parametrize(
    "operation", ["claim", "recovery"], ids=["claim", "recovery"]
)
async def test_sqlite_lock_is_transient_no_progress(
    session_factory, monkeypatch, operation
):
    """Exercises claim_next()/recover_interrupted_jobs() directly against a
    forced sqlite-lock error, so this needs its own outbox with no live
    worker to race the manual calls below."""
    outbox = PersistenceOutbox(
        session_factory,
        persist_response_job,
        request_telemetry.emit_persistence_job,
        settings=Settings(
            PERSISTENCE_MAX_ATTEMPTS=2,
            PERSISTENCE_RETRY_DELAYS_SECONDS=(0.0, 0.0),
            PERSISTENCE_POLL_SECONDS=0.001,
            PERSISTENCE_DRAIN_TIMEOUT_SECONDS=0.05,
        ),
    )
    async with session_factory() as session:
        session.add(User(id="telemetry-route", email="telemetry-route@test", password_hash="x"))
        await session.flush()
        profile = UserProfile(user_id="telemetry-route", profile_text="likes rock")
        session.add(profile)
        await session.commit()
        profile_id = profile.id
    if operation == "claim":
        async with session_factory() as session:
            await outbox.enqueue_and_commit(
                session, "telemetry-locked-claim", profile_id, {}
            )
    else:
        async with session_factory() as session:
            await outbox.enqueue_and_commit(
                session, "telemetry-locked-recovery", profile_id, {}
            )
        claimed = await outbox.claim_next()
        assert claimed is not None

    commit_calls = 0
    rollback_calls = 0

    def locked_factory():
        session = session_factory()
        commit = session.commit
        rollback = session.rollback

        async def commit_with_lock():
            nonlocal commit_calls
            commit_calls += 1
            if commit_calls == 1:
                raise OperationalError(
                    "write", {}, RuntimeError("database is locked")
                )
            await commit()

        async def rollback_and_count():
            nonlocal rollback_calls
            rollback_calls += 1
            await rollback()

        session.commit = commit_with_lock
        session.rollback = rollback_and_count
        return session

    monkeypatch.setattr(outbox, "_session_factory", locked_factory)

    if operation == "claim":
        assert await outbox.claim_next() is None
        claimed = await outbox.claim_next()
        assert claimed is not None
    else:
        assert await outbox.recover_interrupted_jobs() == 0
        assert await outbox.recover_interrupted_jobs() == 1
        recovered = await outbox.get_job("telemetry-locked-recovery")
        assert recovered is not None
        assert recovered.state == "queued"

    assert rollback_calls == 1


async def test_every_planner_action_emits_exactly_one_row(
    db, outbox, monkeypatch, telemetry_stream
):
    """A served turn emits exactly one telemetry row, tagged with the action
    that answered it and an "ok" outcome."""
    await route(db, outbox, monkeypatch, PlanDecision(action="recommend"), pipeline)

    rows_ = rows(telemetry_stream)
    assert len(rows_) == 1
    assert rows_[0]["planner_action"] == "recommend"
    assert rows_[0]["outcome"] == "ok"


async def test_a_cancelled_turn_is_not_recorded_as_a_served_one(
    db, outbox, monkeypatch, telemetry_stream
):
    """CancelledError is a BaseException an `except Exception` handler misses,
    and it is not an error either: the request simply went away."""
    def cancel(monkeypatch):
        async def generate(*_args, **_kwargs):
            raise asyncio.CancelledError()

        monkeypatch.setattr(
            recommendations.recommendation_service, "generate_recommendations", generate
        )

    with pytest.raises(asyncio.CancelledError):
        await route(db, outbox, monkeypatch, PlanDecision(action="recommend"), cancel)

    rows_ = rows(telemetry_stream)
    assert len(rows_) == 1
    assert rows_[0]["outcome"] == "cancelled"
    assert rows_[0]["error"] is None


# --- degraded: the turn that answered through a failure path -------------------


async def test_the_planner_outage_apology_is_an_error_row(
    db, outbox, monkeypatch, telemetry_stream
):
    """The planner's provider is gone, the apology answers, and nothing else in
    the pipeline runs. The listener is served, so the row is degraded too."""
    def unavailable(role):
        raise ValueError(f"Unknown LLM provider '' for role {role!r}")

    monkeypatch.setattr(planner, "get_llm_for_role", unavailable)
    await ensure_user(db, "telemetry-outage")
    profile = UserProfile(user_id="telemetry-outage", profile_text="likes rock")
    db.add(profile)
    await db.flush()
    conversation = await conversation_service.create_or_reuse_draft(db, profile.id)

    result = await recommendations.recommend(
        recommendations.RecommendationsRequest(
            conversation_id=conversation.id, message="me recomenda algo"
        ),
        profile_id=profile.id,
        db=db,
    )
    await outbox.drain(timeout=0.5)

    assert result["summary"] == text("outage_apology", "en")
    row = rows(telemetry_stream)[0]
    assert (row["outcome"], row["degraded"]) == ("error", True)
    assert row["error"] == "planner_provider_outage"
    assert row["planner_action"] == "chitchat"


async def test_the_empty_handed_turn_marks_the_row(monkeypatch):
    """The zero paths all answer through one frame, and none delivers a track.
    Nothing broke here, so the row stays "ok": the pool is honestly empty."""
    async def no_candidates(
        _message, _facts, *, technical_failure=False, record=None, language="en"
    ):
        return "nada dessa vez"

    monkeypatch.setattr(
        recommendation_service.responder, "respond_no_candidates", no_candidates
    )
    record = RequestRecord(funnel={"proposed": 0, "ranked": 0})

    result = await recommendation_service._respond_v2(
        "recommend something", PlanDecision(), constraints(), [], 5,
        gate_batch=[], record=record, language="en",
    )

    assert result.picks == []
    assert (record.outcome, record.degraded) == ("ok", True)
    assert record.error is None


# --- funnel / fallback counters -------------------------------------------------


async def test_fallback_and_truncation_counts_fold_once(
    db, outbox, monkeypatch, telemetry_stream
):
    """Route, direct service, and exception paths each have one drain owner:
    the fallback/truncation counters land on the row's funnel exactly once."""
    fake_v2_stages(monkeypatch)

    await route(
        db,
        outbox,
        monkeypatch,
        PlanDecision(action="recommend"),
        None,
        fallback_roles=("planner",),
        truncations=1,
    )

    row = rows(telemetry_stream)[0]
    assert row["funnel"].get("llm_fallback_planner") == 1
    assert row["funnel"].get("llm_truncated_length") == 1
    assert fallback_counts() == {}
