"""The feedback route: a verdict lands on the caller's own newest recommendation
of that (source, source_id), and nothing else is reachable.
"""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from app.api import feedback as feedback_api
from app.catalog.text_normalize import track_key
from app.models.feedback import Feedback
from app.models.profile import UserProfile
from app.models.recommendation import Recommendation
from app.services import profile_service
from app.services.memory_service import MemoryService

SESSION = "feedback-session"


class _RewriteLLM:
    """Profile-role stand-in serving the rewrite the trigger asks for."""

    async def generate_json(self, messages, temperature, max_tokens=None) -> dict:
        return {"profile_text": "now leans jazz", "display_text": "jazz"}


async def _seed(db, session_id: str, source_id: str, title: str, **extra) -> Recommendation:
    recommendation = Recommendation(
        session_id=session_id,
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


async def _rate_many(db, count: int) -> None:
    """`count` verdicts already banked in the session's rewrite window."""
    memory = MemoryService(db)
    for i in range(count):
        recommendation = await _seed(db, SESSION, f"prior-{i}", f"Prior {i}")
        await memory.record_feedback(SESSION, recommendation.id, "positive")


async def _post(
    db,
    source_id: str,
    sentiment: str,
    session_id: str = SESSION,
    comment: str | None = None,
) -> dict:
    return await feedback_api.submit_feedback(
        feedback_api.FeedbackRequest(
            source="deezer", source_id=source_id, sentiment=sentiment, comment=comment
        ),
        session_id=session_id,
        db=db,
    )


async def test_positive_feedback_attaches_to_the_callers_recommendation(db):
    recommendation = await _seed(db, SESSION, "d1", "Loved Song")

    body = await _post(db, "d1", "positive")

    assert body["recommendation_id"] == recommendation.id
    assert body["sentiment"] == "positive"
    assert isinstance(body["id"], int)
    # One verdict is nowhere near the rewrite window.
    assert body["profile_rewritten"] is False
    # The comment stays out of the response body.
    assert set(body) == {"id", "recommendation_id", "sentiment", "profile_rewritten"}


async def test_negative_feedback_blocks_the_track(db):
    await _seed(db, SESSION, "d2", "Hated Song")

    await _post(db, "d2", "negative")

    assert track_key("Rec Artist", "Hated Song") in await MemoryService(db).active_blocklist(SESSION)


async def test_another_sessions_recommendation_is_not_found(db):
    await _seed(db, "other-session", "d3", "Their Song")

    with pytest.raises(HTTPException) as raised:
        await _post(db, "d3", "positive")

    assert raised.value.status_code == 404


async def test_unknown_source_id_is_not_found(db):
    with pytest.raises(HTTPException) as raised:
        await _post(db, "never-recommended", "positive")

    assert raised.value.status_code == 404


async def test_feedback_attaches_to_the_newest_duplicate(db):
    now = datetime.now(timezone.utc)
    await _seed(db, SESSION, "d4", "Repeat Song", created_at=now - timedelta(days=3))
    newest = await _seed(db, SESSION, "d4", "Repeat Song", created_at=now)

    body = await _post(db, "d4", "positive")

    assert body["recommendation_id"] == newest.id


async def test_resubmitting_without_a_comment_clears_the_stored_one(db):
    await _seed(db, SESSION, "d5", "Commented Song")

    await _post(db, "d5", "positive", comment="x")
    body = await _post(db, "d5", "positive")

    # populate_existing: read the row back rather than the identity map's copy.
    stored = await db.get(Feedback, body["id"], populate_existing=True)
    assert stored.comment is None


async def test_the_verdict_that_fills_the_window_rewrites_the_profile(db, monkeypatch):
    """The 30th verdict trips the rewrite inline, in the same response."""
    monkeypatch.setattr(
        profile_service, "get_llm_for_role", lambda _role: _RewriteLLM()
    )
    db.add(UserProfile(session_id=SESSION, profile_text="likes rock", display_text="rock"))
    await _rate_many(db, 29)
    await _seed(db, SESSION, "d30", "Thirtieth Song")

    body = await _post(db, "d30", "positive")

    assert body["profile_rewritten"] is True
    assert body["display_text"] == "jazz"
    assert body["profile_version"] == 2
