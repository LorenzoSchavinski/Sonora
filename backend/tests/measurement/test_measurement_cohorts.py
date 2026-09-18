"""Cohort fixtures: cohorts.json materialises into exactly the personas the
campaign runs against, resets idempotently and tears down without residue.
"""
import json

from sqlalchemy import func, select

from app.models.conversation import Conversation, Message
from app.models.profile import UserProfile
from app.models.recommendation import Recommendation
from app.models.seen_track import SeenTrack
from app.services.memory_service import MemoryService
from scripts.measurement.cohorts import (
    SESSION_PREFIX,
    load_cohorts,
    materialize,
    teardown,
)

_HEAVY_BLOCKLIST_SIZE = 103  # the captured live session's active blocklist


def _by_name(cohorts):
    return {cohort.name: cohort for cohort in cohorts}


async def _profile(db, user_id: str) -> UserProfile | None:
    result = await db.execute(
        select(UserProfile).where(UserProfile.user_id == user_id)
    )
    return result.scalar_one_or_none()


async def _profile_id(db, user_id: str) -> int:
    return (await _profile(db, user_id)).id


async def _campaign_profile_ids(db) -> list[int]:
    result = await db.execute(
        select(UserProfile.id).where(UserProfile.user_id.like(f"{SESSION_PREFIX}%"))
    )
    return list(result.scalars().all())


async def _campaign_rows(db, model) -> int:
    profile_ids = await _campaign_profile_ids(db)
    if not profile_ids:
        return 0
    result = await db.execute(
        select(func.count()).select_from(model).where(model.profile_id.in_(profile_ids))
    )
    return result.scalar_one()


async def test_materialize_creates_every_cohort_session(db):
    cohorts = await materialize(db)
    assert {c.name for c in cohorts} == {"cold", "heavy", "niche_brpt", "contradictory"}
    for cohort in cohorts:
        assert cohort.user_id.startswith(SESSION_PREFIX)
        assert await _profile(db, cohort.user_id) is not None

    # materialize is a reset, not an append: running it again must not double
    # the cohort session rows.
    await materialize(db)
    assert len(await _campaign_profile_ids(db)) == 4
    assert await _campaign_rows(db, SeenTrack) == _HEAVY_BLOCKLIST_SIZE


async def test_cold_cohort_has_an_empty_profile(db):
    """Profile-neutral means no genres, no core artists, and no blocklist
    history."""
    cold = _by_name(await materialize(db))["cold"]
    profile = await _profile(db, cold.user_id)
    assert profile.profile_text == ""
    assert json.loads(profile.taste_features) == {}
    assert await MemoryService(db).active_blocklist(profile.id) == set()


async def test_heavy_cohort_carries_the_captured_blocklist(db):
    heavy = _by_name(await materialize(db))["heavy"]
    profile = await _profile(db, heavy.user_id)
    blocklist = await MemoryService(db).active_blocklist(profile.id)
    assert len(blocklist) == _HEAVY_BLOCKLIST_SIZE
    assert ("tokyo tefutefu", "ao") in blocklist
    features = json.loads(profile.taste_features)
    assert "TOKYO TEFUTEFU" in features["artists_core"]
    assert "j-rock" in features["genres"]


async def test_contradictory_cohort_is_a_prompt_set_on_its_own_session(db):
    """Contradiction is a property of the message, so the cohort reuses the
    niche profile under its own session and is defined by its prompt group."""
    cohorts = _by_name(await materialize(db))
    contradictory = cohorts["contradictory"]
    assert contradictory.prompt_set == "contradictory"
    assert contradictory.profile.name == "niche_brpt"
    assert contradictory.user_id != cohorts["niche_brpt"].user_id


async def test_teardown_removes_every_trace(db):
    cohorts = await materialize(db)
    profile_id = await _profile_id(db, cohorts[0].user_id)
    # A stray write (e.g. a turn run without NO_PERSIST) goes with the fixtures.
    conversation = Conversation(profile_id=profile_id)
    db.add(conversation)
    await db.flush()
    db.add(Message(conversation_id=conversation.id, role="user", content="stray"))
    db.add(
        Recommendation(
            profile_id=profile_id,
            source="deezer",
            title="Stray",
            artist="Stray",
            title_key="stray",
            artist_key="stray",
            external_url="https://example.invalid",
        )
    )
    await db.commit()
    profile_ids = await _campaign_profile_ids(db)

    await teardown(db)

    assert await db.scalar(
        select(func.count()).select_from(UserProfile).where(UserProfile.user_id.like(f"{SESSION_PREFIX}%"))
    ) == 0
    for model in (SeenTrack, Conversation, Recommendation):
        count = await db.scalar(
            select(func.count()).select_from(model).where(model.profile_id.in_(profile_ids))
        )
        assert count == 0
    messages = (await db.execute(select(func.count()).select_from(Message))).scalar_one()
    assert messages == 0
