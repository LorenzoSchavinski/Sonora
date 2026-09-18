"""The recommend route's exception boundary, the profile-proposal turn, and the
chat verdicts that ride along any planned action.
"""
import asyncio
import json
import logging
from contextlib import nullcontext
from datetime import timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app.api import recommendations
from app.api.recommendations import _DATABASE_FAILURE
from app.catalog.text_normalize import track_key
from app.models.feedback import Feedback
from app.models.persistence_job import PersistenceJob
from app.models.profile import UserProfile
from app.models.recommendation import Recommendation
from app.services import profile_service
from app.services.memory_service import MemoryService
from app.services.persistence_outbox import utc_now
from app.services.planner import PlanDecision, TrackFeedback
from app.services.profile_diff import TASTE_LISTS, FeatureMoves, ProfileDiff
from app.services.profile_service import ProfileConflictError, ProfileUpdate
from app.services.proposal_service import ProposalService
from app.services.reply_text import text
from app.services.request_telemetry import RequestRecord
from tests._profile_helpers import ensure_user


NO_MOVES = {name: {"add": [], "remove": []} for name in TASTE_LISTS}


class _RewriteLLM:
    """Profile-role stand-in serving the rewrite the trigger asks for."""

    async def generate_json(self, messages, temperature, max_tokens=None) -> dict:
        return {"profile_text": "now leans jazz", "display_text": "jazz"}


def _returns(value):
    async def call(*args, **kwargs):
        return value

    return call


def _plans(monkeypatch, decision: PlanDecision) -> dict:
    """Script the planner and capture the recommendation labels it was handed."""
    captured = {}

    async def plan(_profile_id, _message, _db, record=None, recent_recommendations=()):
        captured["recent_recommendations"] = recent_recommendations
        return decision

    monkeypatch.setattr(recommendations.planner, "plan", plan)
    return captured


def _says(monkeypatch, reply: str) -> None:
    async def respond(_message, _history, _record=None, *, language="en"):
        return reply

    monkeypatch.setattr(recommendations.responder, "respond_chitchat", respond)


async def _profile(db, user_id: str) -> int:
    await ensure_user(db, user_id)
    profile = UserProfile(user_id=user_id, profile_text="likes rock", display_text="rock")
    db.add(profile)
    await db.flush()
    return profile.id


async def _seed(db, profile_id: int, source_id: str, title: str) -> Recommendation:
    """One already-delivered recommendation a chat verdict can name."""
    artist_key, title_key = track_key("Rec Artist", title)
    recommendation = Recommendation(
        profile_id=profile_id,
        source="deezer",
        source_id=source_id,
        title=title,
        artist="Rec Artist",
        title_key=title_key,
        artist_key=artist_key,
        external_url="https://example.com/t",
    )
    db.add(recommendation)
    await db.flush()
    return recommendation


async def _queue_job(db, profile_id: int) -> None:
    """A reply enqueued but not drained. Committed so the outbox's own session
    sees it, and dated ahead so the fixture's worker cannot claim it."""
    db.add(
        PersistenceJob(
            request_id=f"pending-{profile_id}",
            profile_id=profile_id,
            payload={},
            next_attempt_at=utc_now() + timedelta(hours=1),
        )
    )
    await db.commit()


async def _verdicts(db, profile_id: int) -> list[tuple[int, str]]:
    result = await db.execute(
        select(Feedback.recommendation_id, Feedback.sentiment)
        .where(Feedback.profile_id == profile_id)
        .order_by(Feedback.id)
    )
    return list(result.all())


async def _chat(db, profile_id: int, message: str) -> dict:
    return await recommendations.recommend(
        recommendations.RecommendationsRequest(message=message),
        profile_id=profile_id,
        db=db,
    )


async def _post(db, profile_id: int | None = None) -> HTTPException:
    with pytest.raises(HTTPException) as raised:
        await recommendations.recommend(
            recommendations.RecommendationsRequest(message="more like that"),
            profile_id=profile_id,
            db=db,
        )
    return raised.value


async def test_profile_load_db_failure_maps_to_503(db, monkeypatch):
    emitted = []

    class _Record:
        def __init__(self):
            self.failure = None
            self.timings = {}

        def stage(self, name):
            self.timings[name] = self.timings.get(name, 0.0)
            return nullcontext()

        def failed(self, exc):
            self.failure = exc

        def emit(self):
            emitted.append(self)

    async def fail_get(_model, _profile_id):
        raise OperationalError("SELECT profile", {}, Exception("database is locked"))

    monkeypatch.setattr(recommendations, "RequestRecord", _Record)
    monkeypatch.setattr(db, "get", fail_get)

    raised = await _post(db, 1)

    assert raised.status_code == 503
    assert raised.detail == _DATABASE_FAILURE
    assert "database is locked" not in str(raised.detail)
    assert len(emitted) == 1
    assert isinstance(emitted[0].failure, OperationalError)
    assert "profile_load" in emitted[0].timings


async def test_enqueue_failure_returns_computed_reply_and_logs(
    db, monkeypatch, caplog
):
    """A reply whose durable save could not be enqueued is still returned; the
    failure is logged, never a 503 and never in the response body."""
    record = RequestRecord()
    monkeypatch.setattr(recommendations, "RequestRecord", lambda: record)
    await ensure_user(db, "session")
    profile = UserProfile(user_id="session", profile_text="likes rock")
    db.add(profile)
    await db.flush()
    profile_id = profile.id
    monkeypatch.setattr(recommendations.planner, "plan", _returns(PlanDecision()))
    monkeypatch.setattr(recommendations, "build_constraints", _returns(object()))

    class _UnavailableOutbox:
        async def start(self):
            pass

        async def enqueue_and_commit(self, *_args, **_kwargs):
            raise RuntimeError("outbox is down")

    async def generate(*_args, **kwargs):
        return await recommendations._reply(
            None, db, profile_id, "reply", kwargs["record"], outbox=_UnavailableOutbox()
        )

    monkeypatch.setattr(
        recommendations.recommendation_service,
        "generate_recommendations",
        generate,
    )

    with caplog.at_level(logging.ERROR, logger="app.api.recommendations"):
        result = await recommendations.recommend(
            recommendations.RecommendationsRequest(message="more like that"),
            profile_id=profile_id,
            db=db,
        )

    assert result == recommendations._envelope("reply") | {"profile_rewritten": False}
    assert "durable persistence enqueue failed" not in json.dumps(result)
    assert record.persistence_state == "enqueue_failed"
    assert record.response_delivery == {
        "status": "delivered",
        "delivered_tracks": [],
        "delivered_count": 0,
    }
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert errors and record.request_id in errors[0].getMessage()


async def test_normal_recommendation_returns_after_enqueue_before_worker_persistence(
    db, outbox, monkeypatch
):
    worker_started = asyncio.Event()
    persistence_finished = asyncio.Event()
    release_worker = asyncio.Event()
    enqueued_request_ids = []

    async def blocked_persistence(_session, _job):
        worker_started.set()
        await release_worker.wait()
        persistence_finished.set()

    outbox._persistence_callback = blocked_persistence
    await ensure_user(db, "durable-response")
    profile = UserProfile(user_id="durable-response", profile_text="likes rock")
    db.add(profile)
    await db.commit()
    profile_id = profile.id

    async def plan(_profile_id, _message, _db, record=None, recent_recommendations=()):
        record.planner_action = "recommend"
        return PlanDecision()

    async def generate(message, _limit, profile_id, session, **kwargs):
        record = kwargs["record"]
        enqueued_request_ids.append(record.request_id)
        items = [{"artist": "Björk", "title": "Jóga"}]
        record.set_response_delivery(items)
        await record.finalize(
            profile_id=profile_id,
            db=session,
            persistence_payload={
                "kind": "assistant_recommendation_response",
                "user_message": {"content": message},
                "assistant_message": {"content": "here you go"},
                "recommendations": [
                    {
                        "source": "deezer",
                        "source_id": "joga",
                        "title": "Jóga",
                        "artist": "Björk",
                        "album": "Homogenic",
                        "cover_url": None,
                        "preview_url": "https://preview/joga",
                        "external_url": "https://example.test/joga",
                        "explanation": "a good fit",
                        "genres": ["art pop"],
                    }
                ],
            },
        )
        return {"items": items, "summary": "here you go", "source_counts": {}}

    monkeypatch.setattr(recommendations.planner, "plan", plan)
    monkeypatch.setattr(recommendations, "build_constraints", _returns(object()))
    monkeypatch.setattr(
        recommendations.recommendation_service,
        "generate_recommendations",
        generate,
    )

    try:
        result = await asyncio.wait_for(
            recommendations.recommend(
                recommendations.RecommendationsRequest(message="recommend something"),
                profile_id=profile_id,
                db=db,
            ),
            timeout=0.5,
        )

        assert result["items"] == [{"artist": "Björk", "title": "Jóga"}]
        await asyncio.wait_for(worker_started.wait(), timeout=0.5)
        job = await outbox.get_job(enqueued_request_ids[0])
        assert job is not None
        assert job.state == "running"
        assert not persistence_finished.is_set()
    finally:
        release_worker.set()
        await outbox.drain(timeout=0.5)


async def _stored_profile(session_factory, user_id: str) -> UserProfile:
    async with session_factory() as session:
        return await session.scalar(
            select(UserProfile).where(UserProfile.user_id == user_id)
        )


async def test_update_profile_holds_a_proposal_and_leaves_the_profile(
    db, session_factory, monkeypatch
):
    await ensure_user(db, "proposal-turn")
    profile = UserProfile(user_id="proposal-turn", profile_text="likes rock", display_text="rock")
    db.add(profile)
    await db.commit()
    profile_id = profile.id
    monkeypatch.setattr(
        recommendations.planner,
        "plan",
        _returns(PlanDecision(action="update_profile", feedback_summary="now into jazz")),
    )
    monkeypatch.setattr(
        recommendations.profile_service,
        "update_from_feedback",
        _returns(
            ProfileUpdate(
                expected_version=1,
                values=(("display_text", "jazz"),),
                diff=ProfileDiff(added=("jazz",), removed=("rock",)),
            )
        ),
    )

    result = await recommendations.recommend(
        recommendations.RecommendationsRequest(message="I'm into jazz now"),
        profile_id=profile_id,
        db=db,
    )

    pending = await ProposalService(db).pending(profile_id)
    assert pending is not None
    assert result["items"] == []
    # The lines added and removed, not the planner's summary, are what the user confirms.
    assert result["proposal"] == {
        "id": pending.id,
        "summary": "+ jazz\n- rock",
        "added": ["jazz"],
        "removed": ["rock"],
        "features": NO_MOVES,
    }
    assert result["summary"] == text("profile_proposal", "en").format(summary="+ jazz\n- rock")
    assert json.loads(pending.values) == {"display_text": "jazz"}
    assert json.loads(pending.diff) == {
        "added": ["jazz"],
        "removed": ["rock"],
        "features": NO_MOVES,
    }
    stored = await _stored_profile(session_factory, "proposal-turn")
    assert (stored.profile_text, stored.display_text, stored.profile_version) == (
        "likes rock", "rock", 1
    )


async def test_feature_moves_ride_in_the_proposal_summary_and_its_fields(db, monkeypatch):
    """The gate enforces taste_features["avoid"], so the list moves are part of
    what the user confirms, one line each, and the client gets them structured."""
    await ensure_user(db, "avoid-turn")
    profile = UserProfile(user_id="avoid-turn", profile_text="likes rock", display_text="rock")
    db.add(profile)
    await db.commit()
    profile_id = profile.id
    monkeypatch.setattr(
        recommendations.planner,
        "plan",
        _returns(PlanDecision(action="update_profile", feedback_summary="no pagode")),
    )
    monkeypatch.setattr(
        recommendations.profile_service,
        "update_from_feedback",
        _returns(
            ProfileUpdate(
                expected_version=1,
                values=(
                    ("display_text", "rock\nno pagode"),
                    ("taste_features", '{"avoid": ["pagode", "sertanejo"]}'),
                ),
                diff=ProfileDiff(
                    added=("no pagode",),
                    avoid=FeatureMoves(add=("pagode", "sertanejo")),
                ),
            )
        ),
    )

    result = await recommendations.recommend(
        recommendations.RecommendationsRequest(message="odeio pagode e sertanejo"),
        profile_id=profile_id,
        db=db,
    )

    summary = "+ no pagode\n+ avoid: pagode\n+ avoid: sertanejo"
    assert result["proposal"]["summary"] == summary
    assert result["proposal"]["features"] == {
        **NO_MOVES,
        "avoid": {"add": ["pagode", "sertanejo"], "remove": []},
    }
    assert result["summary"] == text("profile_proposal", "en").format(summary=summary)


async def test_the_proposal_reply_speaks_the_profiles_language(db, monkeypatch):
    """A pt-BR profile gets the fixed proposal wording in Portuguese; the
    summary lines inside it are whatever the profile service produced."""
    await ensure_user(db, "pt-turn")
    profile = UserProfile(
        user_id="pt-turn", profile_text="likes rock", display_text="rock", language="pt-BR"
    )
    db.add(profile)
    await db.commit()
    profile_id = profile.id
    monkeypatch.setattr(
        recommendations.planner,
        "plan",
        _returns(PlanDecision(action="update_profile", feedback_summary="curte jazz")),
    )
    monkeypatch.setattr(
        recommendations.profile_service,
        "update_from_feedback",
        _returns(
            ProfileUpdate(
                expected_version=1,
                values=(("display_text", "jazz"),),
                diff=ProfileDiff(added=("jazz",)),
            )
        ),
    )

    result = await _chat(db, profile_id, "agora curto jazz")

    assert result["summary"] == text("profile_proposal", "pt-BR").format(summary="+ jazz")
    assert result["summary"].startswith("Essa é a mudança")


@pytest.mark.parametrize(
    "update,key,degraded",
    [
        pytest.param(None, "profile_apology", True, id="no_provider_answered"),
        pytest.param(
            ProfileUpdate(expected_version=1, values=()),
            "profile_nothing_new",
            False,
            id="nothing_durable_to_change",
        ),
    ],
)
async def test_an_update_profile_turn_with_nothing_to_propose_replies_without_a_proposal(
    db, monkeypatch, update, key, degraded
):
    """A provider outage is the apology and marks the turn degraded; a provider
    that answered with no change is a plain reply and nothing is wrong."""
    record = RequestRecord()
    monkeypatch.setattr(recommendations, "RequestRecord", lambda: record)
    await ensure_user(db, "nothing-turn")
    profile = UserProfile(user_id="nothing-turn", profile_text="likes rock", display_text="rock")
    db.add(profile)
    await db.commit()
    profile_id = profile.id
    monkeypatch.setattr(
        recommendations.planner,
        "plan",
        _returns(PlanDecision(action="update_profile", feedback_summary="likes rock")),
    )
    monkeypatch.setattr(recommendations.profile_service, "update_from_feedback", _returns(update))

    result = await _chat(db, profile_id, "remember that I like rock")

    assert result == recommendations._envelope(text(key, "en")) | {"profile_rewritten": False}
    assert record.degraded is degraded
    assert await ProposalService(db).pending(profile_id) is None


async def test_a_version_conflict_answers_409_with_a_code(db, monkeypatch, caplog):
    """The body names the conflict so the app can reload the profile, and the
    session is logged so the race can be traced."""
    await ensure_user(db, "conflict-turn")
    profile = UserProfile(user_id="conflict-turn", profile_text="likes rock")
    db.add(profile)
    await db.commit()
    profile_id = profile.id

    async def plan(*_args, **_kwargs):
        raise ProfileConflictError("profile 'conflict-turn' changed during update")

    monkeypatch.setattr(recommendations.planner, "plan", plan)

    with caplog.at_level(logging.WARNING, logger="app.api.profile"):
        with pytest.raises(HTTPException) as raised:
            await _chat(db, profile_id, "I'm into jazz now")

    assert raised.value.status_code == 409
    assert raised.value.detail == {
        "code": "version_conflict",
        "message": "Profile was updated elsewhere.",
    }
    assert f"profile version conflict for {profile_id}" in caplog.text


async def test_a_pending_proposal_blocks_the_turn_before_the_planner(db, monkeypatch):
    await ensure_user(db, "blocked-turn")
    profile = UserProfile(user_id="blocked-turn", profile_text="likes rock")
    db.add(profile)
    await db.flush()
    profile_id = profile.id
    pending = await ProposalService(db).propose(
        profile_id,
        ProfileUpdate(expected_version=1, values=(("profile_text", "now likes jazz"),)),
        kind="chat",
        summary="jazz instead of rock",
    )
    await db.commit()
    planner_calls = []

    async def plan(*args, **kwargs):
        planner_calls.append(args)
        return PlanDecision()

    monkeypatch.setattr(recommendations.planner, "plan", plan)

    with pytest.raises(HTTPException) as raised:
        await recommendations.recommend(
            recommendations.RecommendationsRequest(message="something new"),
            profile_id=profile_id,
            db=db,
        )

    assert raised.value.status_code == 409
    assert raised.value.detail == {
        "pending_proposal": {
            "id": pending.id,
            "summary": "jazz instead of rock",
            "added": [],
            "removed": [],
            "features": NO_MOVES,
        }
    }
    assert planner_calls == []


# -- chat verdicts ---------------------------------------------------------


async def test_the_planner_is_handed_the_sessions_recent_recommendations(db, monkeypatch):
    profile_id = await _profile(db, "labelled")
    await _seed(db, profile_id, "d1", "First Song")
    await _seed(db, profile_id, "d2", "Second Song")
    captured = _plans(monkeypatch, PlanDecision(action="chitchat"))
    _says(monkeypatch, "hey")

    await _chat(db, profile_id, "hello")

    labels = captured["recent_recommendations"]
    # The block reads oldest first, in the display spelling a verdict names back.
    assert len(labels) == 2
    assert "First Song" in labels[0] and "Second Song" in labels[1]
    assert all("Rec Artist" in label for label in labels)


async def test_a_session_with_no_recommendations_hands_the_planner_nothing(db, monkeypatch):
    profile_id = await _profile(db, "unlabelled")
    captured = _plans(monkeypatch, PlanDecision(action="chitchat"))
    _says(monkeypatch, "hey")

    await _chat(db, profile_id, "hello")

    assert captured["recent_recommendations"] == []


async def test_a_reply_still_in_the_outbox_withholds_the_pool_and_its_verdicts(db, monkeypatch):
    """An undrained reply leaves the pool one reply behind, so every ordinal
    would point at the wrong track: the block is withheld and nothing is rated."""
    profile_id = await _profile(db, "verdict-lagging")
    await _seed(db, profile_id, "d1", "Loved Song")
    await _queue_job(db, profile_id)
    captured = _plans(
        monkeypatch,
        PlanDecision(
            action="chitchat",
            track_feedback=(
                TrackFeedback(artist="Rec Artist", title="Loved Song", sentiment="positive"),
            ),
        ),
    )
    _says(monkeypatch, "noted")

    await _chat(db, profile_id, "loved that one")

    assert captured["recent_recommendations"] == []
    assert await _verdicts(db, profile_id) == []


async def test_an_outbox_check_failure_withholds_the_pool_but_still_answers(
    db, monkeypatch, caplog
):
    """The outbox lookup itself can fail (unconfigured, or a query error); that
    must never cost the reply, only the pool it would have handed the planner."""
    profile_id = await _profile(db, "outbox-down")
    captured = _plans(monkeypatch, PlanDecision(action="chitchat"))
    _says(monkeypatch, "hey")

    def _unavailable(_db):
        raise recommendations.PersistenceEnqueueError("persistence outbox is not configured")

    monkeypatch.setattr(recommendations, "get_bound_outbox", _unavailable)

    with caplog.at_level(logging.WARNING):
        result = await _chat(db, profile_id, "hello")

    assert captured["recent_recommendations"] == []
    assert result == recommendations._envelope("hey") | {"profile_rewritten": False}


async def test_a_verdict_on_a_chitchat_turn_is_recorded_and_the_reply_stands(db, monkeypatch):
    profile_id = await _profile(db, "verdict-chitchat")
    recommendation = await _seed(db, profile_id, "d1", "Loved Song")
    _plans(
        monkeypatch,
        PlanDecision(
            action="chitchat",
            track_feedback=(
                TrackFeedback(artist="Rec Artist", title="Loved Song", sentiment="positive"),
            ),
        ),
    )
    _says(monkeypatch, "glad you liked it")

    result = await _chat(db, profile_id, "loved that one")

    assert await _verdicts(db, profile_id) == [(recommendation.id, "positive")]
    # The envelope is the chitchat reply plus the rewrite block, nothing else.
    assert result == recommendations._envelope("glad you liked it") | {
        "profile_rewritten": False
    }


async def test_a_verdict_on_a_recommend_turn_is_recorded_and_the_picks_stand(db, monkeypatch):
    profile_id = await _profile(db, "verdict-recommend")
    recommendation = await _seed(db, profile_id, "d1", "Hated Song")
    _plans(
        monkeypatch,
        PlanDecision(
            track_feedback=(
                TrackFeedback(artist="Rec Artist", title="Hated Song", sentiment="negative"),
            ),
        ),
    )
    monkeypatch.setattr(recommendations, "build_constraints", _returns(object()))
    monkeypatch.setattr(
        recommendations.recommendation_service,
        "generate_recommendations",
        _returns(
            {
                "items": [{"artist": "Björk", "title": "Jóga"}],
                "summary": "here you go",
                "source_counts": {},
            }
        ),
    )

    result = await _chat(db, profile_id, "not that one, give me another")

    assert await _verdicts(db, profile_id) == [(recommendation.id, "negative")]
    assert result["items"] == [{"artist": "Björk", "title": "Jóga"}]
    assert result["profile_rewritten"] is False


async def test_a_verdict_naming_an_unknown_track_records_nothing(db, monkeypatch):
    profile_id = await _profile(db, "verdict-unknown")
    await _seed(db, profile_id, "d1", "Known Song")
    _plans(
        monkeypatch,
        PlanDecision(
            action="chitchat",
            track_feedback=(
                TrackFeedback(artist="Someone Else", title="Never Sent", sentiment="positive"),
            ),
        ),
    )
    _says(monkeypatch, "tell me more")

    result = await _chat(db, profile_id, "loved the last one")

    assert await _verdicts(db, profile_id) == []
    assert result == recommendations._envelope("tell me more") | {"profile_rewritten": False}


async def test_the_chat_verdict_that_fills_the_window_rewrites_the_profile(db, monkeypatch):
    """The 30th verdict, spoken in chat, trips the rewrite in the same response."""
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: _RewriteLLM())
    profile_id = await _profile(db, "verdict-window")
    memory = MemoryService(db)
    for i in range(29):
        prior = await _seed(db, profile_id, f"prior-{i}", f"Prior {i}")
        await memory.record_feedback(profile_id, prior.id, "positive")
    await _seed(db, profile_id, "d30", "Thirtieth Song")
    _plans(
        monkeypatch,
        PlanDecision(
            action="chitchat",
            track_feedback=(
                TrackFeedback(artist="Rec Artist", title="Thirtieth Song", sentiment="positive"),
            ),
        ),
    )
    _says(monkeypatch, "noted")

    result = await _chat(db, profile_id, "loved that one")

    assert result["profile_rewritten"] is True
    assert result["display_text"] == "jazz"
    assert result["profile_version"] == 2
