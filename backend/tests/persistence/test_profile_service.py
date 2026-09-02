"""Profile-service core write paths: save, edit, the optimistic-version
conflict between two concurrent editors, and NO_PERSIST honoring the arm
without relying on rollback to undo an in-memory rewrite.
"""
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import pytest

from app.api import profile as profile_api
from app.models.profile import UserProfile
from app.services import profile_service
from app.services.request_telemetry import NO_PERSIST, RequestRecord, requested

SESSION = "profile-service"


def _rewrite() -> dict:
    return {"profile_text": "now likes jazz", "display_text": "jazz"}


class _ScriptedLLM:
    """Primary stand-in: each outcome is an error to raise or a dict to serve."""

    def __init__(self, outcomes: list):
        self._outcomes = list(outcomes)
        self.calls = 0

    async def generate_json(self, _messages, temperature, max_tokens=None):
        self.calls += 1
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


async def test_partial_profile_update_preserves_existing_fields(db):
    """save_profile merges into the row: only the given fields change, the
    rest (and the version bump) hold."""
    db.add(
        UserProfile(
            session_id=SESSION,
            profile_text="likes rock",
            display_text="rock",
            taste_features='{"genres": ["rock"]}',
            preferred_catalog="spotify",
            profile_version=4,
        )
    )
    await db.flush()

    profile = await profile_service.save_profile(
        db,
        SESSION,
        {"profile_text": "now likes jazz", "display_text": ""},
    )

    assert profile.profile_text == "now likes jazz"
    assert profile.display_text == "rock"
    assert profile.taste_features == '{"genres": ["rock"]}'
    assert profile.preferred_catalog == "spotify"
    assert profile.profile_version == 5


async def test_profile_edit_applies_the_rewrite_and_bumps_the_version(db, monkeypatch):
    """The edit route runs the rewrite through the LLM, applies the accepted
    text, and reports a served (non-degraded) status."""
    monkeypatch.setattr(
        profile_service, "get_llm_for_role", lambda _role: _ScriptedLLM([_rewrite()])
    )
    db.add(UserProfile(session_id=SESSION, profile_text="likes rock"))
    await db.commit()

    result = await profile_api.edit_profile(
        profile_api.EditProfileRequest(display_text="now jazz only"),
        session_id=SESSION,
        db=db,
    )

    assert result["edit_status"] == "provider"
    assert result["degraded"] is False
    assert result["profile_version"] == 2


async def test_concurrent_profile_updates_do_not_lose_version(db):
    """Two editors load the same version; the second to apply loses with
    ProfileConflictError rather than silently overwriting the first."""
    db.add(UserProfile(session_id=SESSION, profile_text="likes rock"))
    await db.commit()

    factory = async_sessionmaker(
        db.bind, class_=AsyncSession, expire_on_commit=False
    )
    async with factory() as first_db, factory() as second_db:
        first = await profile_service.get_profile(first_db, SESSION)
        await first_db.commit()
        second = await profile_service.get_profile(second_db, SESSION)
        await second_db.commit()

        await profile_service._apply_update(
            first_db, first, {"display_text": "first edit"}, None
        )

        with pytest.raises(profile_service.ProfileConflictError):
            await profile_service._apply_update(
                second_db, second, {"display_text": "second edit"}, None
            )
        await second_db.rollback()

    stored = await profile_service.get_profile(db, SESSION)
    assert stored.display_text == "first edit"
    assert stored.profile_version == 2


async def test_no_persist_leaves_an_edit_rewrite_unapplied(
    db, session_factory, monkeypatch
):
    """NO_PERSIST must not rely on rollback to undo an in-memory rewrite."""
    monkeypatch.setattr(
        profile_service, "get_llm_for_role", lambda _role: _ScriptedLLM([_rewrite()])
    )
    db.add(
        UserProfile(
            session_id=SESSION,
            profile_text="likes rock",
            display_text="rock",
            taste_features='{"genres": ["rock"]}',
            preferred_catalog="spotify",
        )
    )
    await db.commit()
    record = RequestRecord(arms=requested(NO_PERSIST))

    profile = await profile_service.update_from_edit(db, SESSION, "now jazz only", record)

    assert profile.profile_text == "likes rock"
    assert profile.display_text == "rock"
    assert profile.taste_features == '{"genres": ["rock"]}'
    assert profile.preferred_catalog == "spotify"
    async with session_factory() as session:
        stored = await session.scalar(
            select(UserProfile).where(UserProfile.session_id == SESSION)
        )
    assert stored.profile_text == "likes rock"
    assert stored.display_text == "rock"
    assert stored.taste_features == '{"genres": ["rock"]}'
    assert stored.preferred_catalog == "spotify"
