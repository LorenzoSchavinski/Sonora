"""The feedback routes: a chat verdict lands on the newest recommendation of that
(source, source_id) in the chat it was shown in, a library verdict on the
profile's own row by id, and nothing else is reachable.
"""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from app.api import feedback as feedback_api
from app.catalog.text_normalize import track_key
from app.models.conversation import Conversation, Message
from app.models.feedback import Feedback
from app.models.profile import UserProfile
from app.models.recommendation import Recommendation
from app.services import profile_service
from app.services.memory_service import MemoryService
from tests._profile_helpers import ensure_user

SESSION = "feedback-session"


class _RewriteLLM:
    """Profile-role stand-in serving the rewrite the trigger asks for."""

    async def generate_json(
        self, messages, temperature, max_tokens=None, *, response_format=None
    ) -> dict:
        return {"profile_text": "now leans jazz", "display_text": "jazz"}


async def _chat_in(db, user_id: str = SESSION) -> Conversation:
    """A profile and the chat its recommendations were shown in."""
    await ensure_user(db, user_id)
    profile = UserProfile(user_id=user_id, profile_text="", display_text="")
    db.add(profile)
    await db.flush()
    conversation = Conversation(profile_id=profile.id)
    db.add(conversation)
    await db.flush()
    return conversation


async def _seed(
    db, conversation: Conversation, source_id: str, title: str, **extra
) -> Recommendation:
    """One delivered track: the reply that carried it plus its row."""
    message = Message(conversation_id=conversation.id, role="assistant", content="here")
    db.add(message)
    await db.flush()
    recommendation = Recommendation(
        profile_id=conversation.profile_id,
        message_id=message.id,
        source="deezer",
        source_id=source_id,
        title=title,
        artist="Rec Artist",
        title_key=track_key("Rec Artist", title)[1],
        artist_key=track_key("Rec Artist", title)[0],
        external_url="https://example.com/t",
        **extra,
    )
    db.add(recommendation)
    await db.flush()
    return recommendation


async def _rate_many(db, conversation: Conversation, count: int) -> None:
    """`count` verdicts already banked in the session's rewrite window."""
    memory = MemoryService(db)
    for i in range(count):
        recommendation = await _seed(db, conversation, f"prior-{i}", f"Prior {i}")
        await memory.record_feedback(
            conversation.profile_id, recommendation.id, "positive"
        )


async def _post(
    db,
    conversation: Conversation,
    source_id: str,
    sentiment: str,
    comment: str | None = None,
    profile_id: int | None = None,
) -> dict:
    return await feedback_api.submit_feedback(
        feedback_api.FeedbackRequest(
            conversation_id=conversation.id,
            source="deezer",
            source_id=source_id,
            sentiment=sentiment,
            comment=comment,
        ),
        profile_id=conversation.profile_id if profile_id is None else profile_id,
        db=db,
    )


async def test_positive_feedback_attaches_to_the_callers_recommendation(db):
    conversation = await _chat_in(db)
    recommendation = await _seed(db, conversation, "d1", "Loved Song")

    body = await _post(db, conversation, "d1", "positive")

    assert body["recommendation_id"] == recommendation.id
    assert body["sentiment"] == "positive"
    assert isinstance(body["id"], int)
    # One verdict is nowhere near the rewrite window.
    assert body["profile_rewritten"] is False
    # The comment stays out of the response body.
    assert set(body) == {"id", "recommendation_id", "sentiment", "profile_rewritten"}


async def test_negative_feedback_blocks_the_track(db):
    conversation = await _chat_in(db)
    await _seed(db, conversation, "d2", "Hated Song")

    await _post(db, conversation, "d2", "negative")

    blocklist = await MemoryService(db).active_blocklist(conversation.profile_id)
    assert track_key("Rec Artist", "Hated Song") in blocklist


async def test_another_sessions_recommendation_is_not_found(db):
    conversation = await _chat_in(db)
    theirs = await _chat_in(db, "other-session")
    await _seed(db, theirs, "d3", "Their Song")

    with pytest.raises(HTTPException) as raised:
        await _post(db, theirs, "d3", "positive", profile_id=conversation.profile_id)

    assert raised.value.status_code == 404


async def test_unknown_source_id_is_not_found(db):
    conversation = await _chat_in(db)
    with pytest.raises(HTTPException) as raised:
        await _post(db, conversation, "never-recommended", "positive")

    assert raised.value.status_code == 404


async def test_feedback_attaches_to_the_newest_duplicate(db):
    conversation = await _chat_in(db)
    now = datetime.now(timezone.utc)
    await _seed(
        db, conversation, "d4", "Repeat Song", created_at=now - timedelta(days=3)
    )
    newest = await _seed(db, conversation, "d4", "Repeat Song", created_at=now)

    body = await _post(db, conversation, "d4", "positive")

    assert body["recommendation_id"] == newest.id


async def test_resubmitting_without_a_comment_clears_the_stored_one(db):
    conversation = await _chat_in(db)
    await _seed(db, conversation, "d5", "Commented Song")

    await _post(db, conversation, "d5", "positive", comment="x")
    body = await _post(db, conversation, "d5", "positive")

    # populate_existing: read the row back rather than the identity map's copy.
    stored = await db.get(Feedback, body["id"], populate_existing=True)
    assert stored.comment is None


async def _put(db, profile_id: int, recommendation_id: int, sentiment: str) -> dict:
    return await feedback_api.set_verdict(
        recommendation_id,
        feedback_api.VerdictRequest(sentiment=sentiment),
        profile_id=profile_id,
        db=db,
    )


async def test_a_verdict_by_id_flips_the_stored_one(db):
    conversation = await _chat_in(db)
    recommendation = await _seed(db, conversation, "d6", "Flipped Song")
    await _put(db, conversation.profile_id, recommendation.id, "negative")

    body = await _put(db, conversation.profile_id, recommendation.id, "positive")

    stored = await db.get(Feedback, body["id"], populate_existing=True)
    assert (stored.recommendation_id, stored.sentiment) == (recommendation.id, "positive")


async def test_a_verdict_by_id_on_another_profiles_row_is_not_found(db):
    conversation = await _chat_in(db)
    theirs = await _chat_in(db, "other-session")
    recommendation = await _seed(db, theirs, "d7", "Their Song")

    with pytest.raises(HTTPException) as raised:
        await _put(db, conversation.profile_id, recommendation.id, "positive")

    assert raised.value.status_code == 404


async def test_the_verdict_that_fills_the_window_rewrites_the_profile(db, monkeypatch):
    """The 30th verdict trips the rewrite inline, in the same response."""
    monkeypatch.setattr(
        profile_service, "get_llm_for_role", lambda _role: _RewriteLLM()
    )
    conversation = await _chat_in(db)
    profile = await db.get(UserProfile, conversation.profile_id)
    profile.profile_text, profile.display_text = "likes rock", "rock"
    await db.flush()
    await _rate_many(db, conversation, 29)
    await _seed(db, conversation, "d30", "Thirtieth Song")

    body = await _post(db, conversation, "d30", "positive")

    assert body["profile_rewritten"] is True
    assert body["display_text"] == "jazz"
    assert body["profile_version"] == 2
