"""The recommend route's exception boundary, the chat it writes its turn into,
the profile-proposal turn, the progress poll, and the chat verdicts that ride
along any planned action.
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
from app.models.conversation import Conversation, Message
from app.models.feedback import Feedback
from app.models.persistence_job import PersistenceJob
from app.models.profile import UserProfile
from app.models.recommendation import Recommendation
from app.services import conversation_service, profile_service
from app.services.memory_service import MemoryService
from app.services.persistence_handler import persist_response_job
from app.services.persistence_outbox import utc_now
from app.services.planner import PlanDecision, TrackFeedback
from app.services.profile_diff import TASTE_LISTS, FeatureMoves, ProfileDiff
from app.services.profile_service import ProfileConflictError, ProfileUpdate
from app.services.proposal_service import ProposalService
from app.services.reply_text import text
from app.services.request_telemetry import RequestRecord
from tests._profile_helpers import delivered_reply, ensure_user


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

    async def plan(
        _profile_id, _conversation_id, _message, _db, record=None,
        recent_recommendations=(), pending_terms=(),
    ):
        captured["recent_recommendations"] = recent_recommendations
        return decision

    monkeypatch.setattr(recommendations.planner, "plan", plan)
    return captured


def _says(monkeypatch, reply: str) -> dict:
    """Script the chitchat reply and capture the verdicts and summary it was handed."""
    captured = {}

    async def respond(
        _message, _history, _record=None, *, language="en", verdicts=(), unmatched=0,
        profile_summary="",
    ):
        captured.update(verdicts=verdicts, unmatched=unmatched, profile_summary=profile_summary)
        return reply

    monkeypatch.setattr(recommendations.responder, "respond_chitchat", respond)
    return captured


async def _profile(db, user_id: str, **fields) -> UserProfile:
    await ensure_user(db, user_id)
    profile = UserProfile(
        user_id=user_id,
        **{"profile_text": "likes rock", "display_text": "rock", **fields},
    )
    db.add(profile)
    await db.flush()
    return profile


async def _chat_in(db, user_id: str, **fields) -> Conversation:
    """A profile and the chat its turns run in."""
    profile = await _profile(db, user_id, **fields)
    return await conversation_service.create_or_reuse_draft(db, profile.id)


async def _seed(db, conversation: Conversation, source_id: str, title: str) -> Recommendation:
    """One already-delivered recommendation of that chat a verdict can name."""
    _, recs = await delivered_reply(
        db,
        conversation.profile_id,
        [
            {
                "source": "deezer",
                "source_id": source_id,
                "title": title,
                "artist": "Rec Artist",
                "external_url": "https://example.com/t",
            }
        ],
        conversation_id=conversation.id,
    )
    return recs[0]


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


async def _transcript(db, conversation: Conversation) -> list[tuple[str, str]]:
    result = await db.execute(
        select(Message.role, Message.content)
        .where(Message.conversation_id == conversation.id)
        .order_by(Message.id)
    )
    return list(result.all())


async def _chat(db, conversation: Conversation, message: str) -> dict:
    return await recommendations.recommend(
        recommendations.RecommendationsRequest(
            conversation_id=conversation.id, message=message
        ),
        profile_id=conversation.profile_id,
        db=db,
    )


async def _post(db, conversation_id: int, profile_id: int | None = None) -> HTTPException:
    with pytest.raises(HTTPException) as raised:
        await recommendations.recommend(
            recommendations.RecommendationsRequest(
                conversation_id=conversation_id, message="more like that"
            ),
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

    raised = await _post(db, 1, 1)

    assert raised.status_code == 503
    assert raised.detail == _DATABASE_FAILURE
    assert "database is locked" not in str(raised.detail)
    assert len(emitted) == 1
    assert isinstance(emitted[0].failure, OperationalError)
    assert "profile_load" in emitted[0].timings


async def test_another_profiles_chat_is_not_found(db, monkeypatch):
    """Ownership is checked before the planner, so a foreign chat costs no LLM
    call and the answer does not confirm it exists."""
    theirs = await _chat_in(db, "chat-owner")
    mine = await _profile(db, "chat-intruder")
    planner_calls = []

    async def plan(*args, **kwargs):
        planner_calls.append(args)
        return PlanDecision()

    monkeypatch.setattr(recommendations.planner, "plan", plan)

    raised = await _post(db, theirs.id, mine.id)

    assert raised.status_code == 404
    assert raised.detail["code"] == "no_conversation"
    assert planner_calls == []


async def test_the_turn_is_in_the_transcript_before_the_outbox_drains(
    db, outbox, monkeypatch
):
    """The listener's question and the reply are committed by the route itself;
    only the recommendation rows wait on the worker."""
    worker_started = asyncio.Event()
    release_worker = asyncio.Event()

    async def blocked_persistence(session, job):
        worker_started.set()
        await release_worker.wait()
        await persist_response_job(session, job)

    outbox._persistence_callback = blocked_persistence
    conversation = await _chat_in(db, "sync-transcript")
    await db.commit()
    captured = {}

    async def generate(message, _limit, profile_id, session, conversation_, **kwargs):
        record = kwargs["record"]
        items = [{"artist": "Björk", "title": "Jóga"}]
        record.set_response_delivery(items)
        message_id = await conversation_service.record_turn(
            session, conversation_, message, "here you go"
        )
        captured["payload_message_id"] = message_id
        await record.finalize(
            profile_id=profile_id,
            db=session,
            persistence_payload={
                "kind": "assistant_recommendation_response",
                "conversation_id": conversation_.id,
                "message_id": message_id,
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
        return {
            "items": items,
            "summary": "here you go",
            "source_counts": {},
            "conversation_id": conversation_.id,
            "message_id": message_id,
        }

    monkeypatch.setattr(recommendations.planner, "plan", _returns(PlanDecision()))
    monkeypatch.setattr(recommendations, "build_constraints", _returns(object()))
    monkeypatch.setattr(
        recommendations.recommendation_service, "generate_recommendations", generate
    )

    result = await asyncio.wait_for(
        _chat(db, conversation, "recommend something"), timeout=0.5
    )
    await asyncio.wait_for(worker_started.wait(), timeout=0.5)

    assert result["conversation_id"] == conversation.id
    assert result["message_id"] == captured["payload_message_id"]
    # Committed by the route, while the worker still holds its own job.
    assert await _transcript(db, conversation) == [
        ("user", "recommend something"),
        ("assistant", "here you go"),
    ]
    assert (await db.execute(select(Recommendation))).scalars().all() == []

    await db.rollback()
    release_worker.set()
    await outbox.drain(timeout=0.5)

    stored = (await db.execute(select(Recommendation))).scalars().all()
    assert [(r.message_id, r.title) for r in stored] == [(result["message_id"], "Jóga")]


async def test_the_first_message_names_the_chat_and_every_turn_restamps_it(
    db, monkeypatch
):
    """The history list orders on updated_at, and the title is the first message,
    whitespace collapsed and cut to 40 chars."""
    conversation = await _chat_in(db, "titled")
    opened_at = conversation.updated_at
    _plans(monkeypatch, PlanDecision(action="chitchat"))
    _says(monkeypatch, "hey")

    await _chat(
        db, conversation, "something   upbeat\nfor the   gym  today please and more"
    )
    named_at = conversation.updated_at
    await _chat(db, conversation, "more of that")

    assert conversation.title == "something upbeat for the gym today pleas"
    assert opened_at < named_at < conversation.updated_at


async def test_enqueue_failure_returns_computed_reply_and_logs(
    db, monkeypatch, caplog
):
    """A reply whose durable save could not be enqueued is still returned, and
    the transcript it already committed stands; the failure is logged, never a
    503 and never in the response body."""
    record = RequestRecord()
    monkeypatch.setattr(recommendations, "RequestRecord", lambda: record)
    conversation = await _chat_in(db, "enqueue-down")
    monkeypatch.setattr(recommendations.planner, "plan", _returns(PlanDecision()))
    monkeypatch.setattr(recommendations, "build_constraints", _returns(object()))

    class _UnavailableOutbox:
        async def start(self):
            pass

        async def enqueue_and_commit(self, *_args, **_kwargs):
            raise RuntimeError("outbox is down")

    async def generate(message, _limit, _profile_id, session, conversation_, **kwargs):
        return await recommendations._reply(
            session,
            conversation_,
            conversation_.profile_id,
            "reply",
            kwargs["record"],
            user_message=message,
            outbox=_UnavailableOutbox(),
        )

    monkeypatch.setattr(
        recommendations.recommendation_service,
        "generate_recommendations",
        generate,
    )

    with caplog.at_level(logging.ERROR, logger="app.api.recommendations"):
        result = await _chat(db, conversation, "more like that")

    assert result == recommendations._envelope(
        "reply", conversation.id, result["message_id"]
    ) | {"profile_rewritten": False}
    assert "durable persistence enqueue failed" not in json.dumps(result)
    assert record.persistence_state == "enqueue_failed"
    assert await _transcript(db, conversation) == [
        ("user", "more like that"),
        ("assistant", "reply"),
    ]
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert errors and record.request_id in errors[0].getMessage()


async def test_a_crashed_turn_keeps_the_question_in_the_transcript(db, monkeypatch):
    """No reply is invented, but the chat still shows what was asked."""
    conversation = await _chat_in(db, "crashed")

    async def explode(*_args, **_kwargs):
        raise RuntimeError("planner blew up")

    monkeypatch.setattr(recommendations.planner, "plan", explode)

    raised = await _post(db, conversation.id, conversation.profile_id)

    assert raised.status_code == 500
    assert await _transcript(db, conversation) == [("user", "more like that")]
    assert conversation.title == "more like that"


async def test_progress_reads_the_running_step_and_no_turn_leaves_one(db, monkeypatch):
    """A poll mid-planner sees its public step; a finished turn clears it."""
    conversation = await _chat_in(db, "progress-turn")
    planning, release = asyncio.Event(), asyncio.Event()

    async def paused_plan(*_args, **_kwargs):
        planning.set()
        await release.wait()
        return PlanDecision(action="chitchat")

    def poll():
        return recommendations.progress(conversation.id, profile_id=conversation.profile_id)

    monkeypatch.setattr(recommendations.planner, "plan", paused_plan)
    _says(monkeypatch, "hey")
    turn = asyncio.create_task(_chat(db, conversation, "hello"))
    await asyncio.wait_for(planning.wait(), timeout=0.5)
    assert await poll() == {"stage": "understanding"}
    release.set()
    await turn
    assert await poll() == {"stage": None}


async def _stored_profile(session_factory, user_id: str) -> UserProfile:
    async with session_factory() as session:
        return await session.scalar(
            select(UserProfile).where(UserProfile.user_id == user_id)
        )


async def test_update_profile_holds_a_proposal_and_leaves_the_profile(
    db, session_factory, monkeypatch
):
    conversation = await _chat_in(db, "proposal-turn")
    await db.commit()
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

    result = await _chat(db, conversation, "I'm into jazz now")

    pending = await ProposalService(db).pending(conversation.profile_id)
    assert pending is not None
    assert result["items"] == []
    # The lines added and removed, not the planner's summary, are what the user confirms.
    assert result["proposal"] == {
        "id": pending.id,
        "summary": "+ jazz\n- rock",
        "added": ["jazz"],
        "removed": ["rock"],
        "features": NO_MOVES,
        "proposed": {
            "display_text": "jazz",
            "genres": [], "artists_core": [], "instruments": [], "avoid": [],
        },
    }
    assert result["summary"] == text("profile_proposal", "en").format(summary="+ jazz\n- rock")
    assert json.loads(pending.values) == {"display_text": "jazz"}
    assert json.loads(pending.diff) == {
        "added": ["jazz"],
        "removed": ["rock"],
        "features": NO_MOVES,
    }
    # The proposal belongs to the chat that announced it, and the reply links back.
    assert pending.conversation_id == conversation.id
    announced = await db.get(Message, result["message_id"])
    assert announced.proposal_id == pending.id
    stored = await _stored_profile(session_factory, "proposal-turn")
    assert (stored.profile_text, stored.display_text, stored.profile_version) == (
        "likes rock", "rock", 1
    )


async def test_feature_moves_ride_in_the_proposal_summary_and_its_fields(db, monkeypatch):
    """The gate enforces taste_features["avoid"], so the list moves are part of
    what the user confirms, one line each, and the client gets them structured."""
    conversation = await _chat_in(db, "avoid-turn")
    await db.commit()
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

    result = await _chat(db, conversation, "odeio pagode e sertanejo")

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
    conversation = await _chat_in(db, "pt-turn", language="pt-BR")
    await db.commit()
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

    result = await _chat(db, conversation, "agora curto jazz")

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
    conversation = await _chat_in(db, "nothing-turn")
    await db.commit()
    monkeypatch.setattr(
        recommendations.planner,
        "plan",
        _returns(PlanDecision(action="update_profile", feedback_summary="likes rock")),
    )
    monkeypatch.setattr(recommendations.profile_service, "update_from_feedback", _returns(update))

    result = await _chat(db, conversation, "remember that I like rock")

    assert result == recommendations._envelope(
        text(key, "en"), conversation.id, result["message_id"]
    ) | {"profile_rewritten": False}
    assert record.degraded is degraded
    assert await ProposalService(db).pending(conversation.profile_id) is None


async def test_a_version_conflict_answers_409_with_a_code(db, monkeypatch, caplog):
    """The body names the conflict so the app can reload the profile, and the
    session is logged so the race can be traced."""
    conversation = await _chat_in(db, "conflict-turn")
    await db.commit()

    async def plan(*_args, **_kwargs):
        raise ProfileConflictError("profile 'conflict-turn' changed during update")

    monkeypatch.setattr(recommendations.planner, "plan", plan)

    with caplog.at_level(logging.WARNING, logger="app.api.profile"):
        with pytest.raises(HTTPException) as raised:
            await _chat(db, conversation, "I'm into jazz now")

    assert raised.value.status_code == 409
    assert raised.value.detail == {
        "code": "version_conflict",
        "message": "Profile was updated elsewhere.",
    }
    assert f"profile version conflict for {conversation.profile_id}" in caplog.text


async def test_a_pending_proposal_blocks_the_turn_before_the_planner(db, monkeypatch):
    """The refusal names the chat the proposal is waiting in, so the client can
    take the user there to answer it."""
    conversation = await _chat_in(db, "blocked-turn")
    pending = await ProposalService(db).propose(
        conversation.profile_id,
        ProfileUpdate(expected_version=1, values=(("profile_text", "now likes jazz"),)),
        kind="chat",
        summary="jazz instead of rock",
        conversation_id=conversation.id,
    )
    await db.commit()
    planner_calls = []

    async def plan(*args, **kwargs):
        planner_calls.append(args)
        return PlanDecision()

    monkeypatch.setattr(recommendations.planner, "plan", plan)

    raised = await _post(db, conversation.id, conversation.profile_id)

    assert raised.status_code == 409
    assert raised.detail == {
        "pending_proposal": {
            "id": pending.id,
            "summary": "jazz instead of rock",
            "added": [],
            "removed": [],
            "features": NO_MOVES,
            "proposed": {
                "display_text": "rock",
                "genres": [], "artists_core": [], "instruments": [], "avoid": [],
            },
            "conversation_id": conversation.id,
        }
    }
    assert planner_calls == []


# -- chat verdicts ---------------------------------------------------------


async def test_the_planner_is_handed_the_chats_recent_recommendations(db, monkeypatch):
    conversation = await _chat_in(db, "labelled")
    await _seed(db, conversation, "d1", "First Song")
    await _seed(db, conversation, "d2", "Second Song")
    captured = _plans(monkeypatch, PlanDecision(action="chitchat"))
    _says(monkeypatch, "hey")

    await _chat(db, conversation, "hello")

    labels = captured["recent_recommendations"]
    # The block reads oldest first, in the display spelling a verdict names back.
    assert len(labels) == 2
    assert "First Song" in labels[0] and "Second Song" in labels[1]
    assert all("Rec Artist" in label for label in labels)


async def test_another_chats_recommendations_are_not_this_turns_pool(db, monkeypatch):
    """Ordinals are per chat, so a verdict here can only name what was shown here."""
    conversation = await _chat_in(db, "pool-scoped")
    elsewhere = Conversation(profile_id=conversation.profile_id)
    db.add(elsewhere)
    await db.flush()
    await _seed(db, elsewhere, "d1", "Elsewhere Song")
    captured = _plans(monkeypatch, PlanDecision(action="chitchat"))
    _says(monkeypatch, "hey")

    await _chat(db, conversation, "hello")

    assert captured["recent_recommendations"] == []


async def test_a_reply_still_in_the_outbox_withholds_the_pool_and_its_verdicts(db, monkeypatch):
    """An undrained reply leaves the pool one reply behind, so every ordinal
    would point at the wrong track: the block is withheld and nothing is rated."""
    conversation = await _chat_in(db, "verdict-lagging")
    await _seed(db, conversation, "d1", "Loved Song")
    await _queue_job(db, conversation.profile_id)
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

    await _chat(db, conversation, "loved that one")

    assert captured["recent_recommendations"] == []
    assert await _verdicts(db, conversation.profile_id) == []


async def test_an_outbox_check_failure_withholds_the_pool_but_still_answers(
    db, monkeypatch, caplog
):
    """The outbox lookup itself can fail (unconfigured, or a query error); that
    must never cost the reply, only the pool it would have handed the planner."""
    conversation = await _chat_in(db, "outbox-down")
    captured = _plans(monkeypatch, PlanDecision(action="chitchat"))
    _says(monkeypatch, "hey")

    def _unavailable(_db):
        raise recommendations.PersistenceEnqueueError("persistence outbox is not configured")

    monkeypatch.setattr(recommendations, "get_bound_outbox", _unavailable)

    with caplog.at_level(logging.WARNING):
        result = await _chat(db, conversation, "hello")

    assert captured["recent_recommendations"] == []
    assert result == recommendations._envelope(
        "hey", conversation.id, result["message_id"]
    ) | {"profile_rewritten": False}


async def test_a_verdict_on_a_chitchat_turn_is_recorded_and_the_reply_stands(db, monkeypatch):
    conversation = await _chat_in(db, "verdict-chitchat")
    recommendation = await _seed(db, conversation, "d1", "Loved Song")
    _plans(
        monkeypatch,
        PlanDecision(
            action="chitchat",
            track_feedback=(
                TrackFeedback(artist="Rec Artist", title="Loved Song", sentiment="positive"),
            ),
        ),
    )
    said = _says(monkeypatch, "glad you liked it")

    result = await _chat(db, conversation, "loved that one")

    assert await _verdicts(db, conversation.profile_id) == [(recommendation.id, "positive")]
    assert said == {
        "verdicts": [("Rec Artist", "Loved Song", "positive")], "unmatched": 0,
        "profile_summary": "rock",
    }
    # The envelope is the chitchat reply plus the rewrite block, nothing else.
    assert result == recommendations._envelope(
        "glad you liked it", conversation.id, result["message_id"]
    ) | {"profile_rewritten": False}


async def test_a_verdict_on_a_recommend_turn_is_recorded_and_the_picks_stand(db, monkeypatch):
    conversation = await _chat_in(db, "verdict-recommend")
    recommendation = await _seed(db, conversation, "d1", "Hated Song")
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
                "conversation_id": conversation.id,
                "message_id": None,
            }
        ),
    )

    result = await _chat(db, conversation, "not that one, give me another")

    assert await _verdicts(db, conversation.profile_id) == [(recommendation.id, "negative")]
    assert result["items"] == [{"artist": "Björk", "title": "Jóga"}]
    assert result["profile_rewritten"] is False


async def test_a_verdict_naming_an_unknown_track_records_nothing(db, monkeypatch):
    conversation = await _chat_in(db, "verdict-unknown")
    await _seed(db, conversation, "d1", "Known Song")
    _plans(
        monkeypatch,
        PlanDecision(
            action="chitchat",
            track_feedback=(
                TrackFeedback(artist="Someone Else", title="Never Sent", sentiment="positive"),
            ),
        ),
    )
    said = _says(monkeypatch, "tell me more")

    result = await _chat(db, conversation, "loved the last one")

    assert await _verdicts(db, conversation.profile_id) == []
    assert said == {"verdicts": [], "unmatched": 1, "profile_summary": "rock"}
    assert result == recommendations._envelope(
        "tell me more", conversation.id, result["message_id"]
    ) | {"profile_rewritten": False}


async def test_the_chat_verdict_that_fills_the_window_rewrites_the_profile(db, monkeypatch):
    """The 30th verdict, spoken in chat, trips the rewrite in the same response."""
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: _RewriteLLM())
    conversation = await _chat_in(db, "verdict-window")
    memory = MemoryService(db)
    for i in range(29):
        prior = await _seed(db, conversation, f"prior-{i}", f"Prior {i}")
        await memory.record_feedback(conversation.profile_id, prior.id, "positive")
    await _seed(db, conversation, "d30", "Thirtieth Song")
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

    result = await _chat(db, conversation, "loved that one")

    assert result["profile_rewritten"] is True
    assert result["display_text"] == "jazz"
    assert result["profile_version"] == 2
