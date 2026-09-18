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
from tests._profile_helpers import ensure_user

SESSION = "feedback-session"


class _RewriteLLM:
    """Profile-role stand-in serving the rewrite the trigger asks for."""

    async def generate_json(self, messages, temperature, max_tokens=None) -> dict:
        return {"profile_text": "now leans jazz", "display_text": "jazz"}


async def _profile(db, user_id: str = SESSION) -> int:
    await ensure_user(db, user_id)
    profile = UserProfile(user_id=user_id, profile_text="", display_text="")
    db.add(profile)
    await db.flush()
    return profile.id


async def _seed(db, profile_id: int, source_id: str, title: str, **extra) -> Recommendation:
    recommendation = Recommendation(
        profile_id=profile_id,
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


async def _rate_many(db, profile_id: int, count: int) -> None:
    """`count` verdicts already banked in the session's rewrite window."""
    memory = MemoryService(db)
    for i in range(count):
        recommendation = await _seed(db, profile_id, f"prior-{i}", f"Prior {i}")
        await memory.record_feedback(profile_id, recommendation.id, "positive")


async def _post(
    db,
    profile_id: int,
    source_id: str,
    sentiment: str,
    comment: str | None = None,
) -> dict:
    return await feedback_api.submit_feedback(
        feedback_api.FeedbackRequest(
            source="deezer", source_id=source_id, sentiment=sentiment, comment=comment
        ),
        profile_id=profile_id,
        db=db,
    )


async def test_positive_feedback_attaches_to_the_callers_recommendation(db):
    profile_id = await _profile(db)
    recommendation = await _seed(db, profile_id, "d1", "Loved Song")

    body = await _post(db, profile_id, "d1", "positive")

    assert body["recommendation_id"] == recommendation.id
    assert body["sentiment"] == "positive"
    assert isinstance(body["id"], int)
    # One verdict is nowhere near the rewrite window.
    assert body["profile_rewritten"] is False
    # The comment stays out of the response body.
    assert set(body) == {"id", "recommendation_id", "sentiment", "profile_rewritten"}


async def test_negative_feedback_blocks_the_track(db):
    profile_id = await _profile(db)
    await _seed(db, profile_id, "d2", "Hated Song")

    await _post(db, profile_id, "d2", "negative")

    assert track_key("Rec Artist", "Hated Song") in await MemoryService(db).active_blocklist(profile_id)


async def test_another_sessions_recommendation_is_not_found(db):
    profile_id = await _profile(db)
    other_id = await _profile(db, "other-session")
    await _seed(db, other_id, "d3", "Their Song")

    with pytest.raises(HTTPException) as raised:
        await _post(db, profile_id, "d3", "positive")

    assert raised.value.status_code == 404


async def test_unknown_source_id_is_not_found(db):
    profile_id = await _profile(db)
    with pytest.raises(HTTPException) as raised:
        await _post(db, profile_id, "never-recommended", "positive")

    assert raised.value.status_code == 404


async def test_feedback_attaches_to_the_newest_duplicate(db):
    profile_id = await _profile(db)
    now = datetime.now(timezone.utc)
    await _seed(db, profile_id, "d4", "Repeat Song", created_at=now - timedelta(days=3))
    newest = await _seed(db, profile_id, "d4", "Repeat Song", created_at=now)

    body = await _post(db, profile_id, "d4", "positive")

    assert body["recommendation_id"] == newest.id


async def test_resubmitting_without_a_comment_clears_the_stored_one(db):
    profile_id = await _profile(db)
    await _seed(db, profile_id, "d5", "Commented Song")

    await _post(db, profile_id, "d5", "positive", comment="x")
    body = await _post(db, profile_id, "d5", "positive")

    # populate_existing: read the row back rather than the identity map's copy.
    stored = await db.get(Feedback, body["id"], populate_existing=True)
    assert stored.comment is None


async def test_the_verdict_that_fills_the_window_rewrites_the_profile(db, monkeypatch):
    """The 30th verdict trips the rewrite inline, in the same response."""
    monkeypatch.setattr(
        profile_service, "get_llm_for_role", lambda _role: _RewriteLLM()
    )
    await ensure_user(db, SESSION)
    profile = UserProfile(user_id=SESSION, profile_text="likes rock", display_text="rock")
    db.add(profile)
    await db.flush()
    profile_id = profile.id
    await _rate_many(db, profile_id, 29)
    await _seed(db, profile_id, "d30", "Thirtieth Song")

    body = await _post(db, profile_id, "d30", "positive")

    assert body["profile_rewritten"] is True
    assert body["display_text"] == "jazz"
    assert body["profile_version"] == 2
