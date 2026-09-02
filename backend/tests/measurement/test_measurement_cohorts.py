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


async def _profile(db, session_id: str) -> UserProfile | None:
    result = await db.execute(
        select(UserProfile).where(UserProfile.session_id == session_id)
    )
    return result.scalar_one_or_none()


async def _campaign_rows(db, model) -> int:
    result = await db.execute(
        select(func.count())
        .select_from(model)
        .where(model.session_id.like(f"{SESSION_PREFIX}%"))
    )
    return result.scalar_one()


async def test_materialize_creates_every_cohort_session(db):
    cohorts = await materialize(db)
    assert {c.name for c in cohorts} == {"cold", "heavy", "niche_brpt", "contradictory"}
    for cohort in cohorts:
        assert cohort.session_id.startswith(SESSION_PREFIX)
        assert await _profile(db, cohort.session_id) is not None

    # materialize is a reset, not an append: running it again must not double
    # the cohort session rows.
    await materialize(db)
    assert await _campaign_rows(db, UserProfile) == 4
    assert await _campaign_rows(db, SeenTrack) == _HEAVY_BLOCKLIST_SIZE


async def test_cold_cohort_has_an_empty_profile(db):
    """Profile-neutral means no genres, no core artists, and no blocklist
    history."""
    cold = _by_name(await materialize(db))["cold"]
    profile = await _profile(db, cold.session_id)
    assert profile.profile_text == ""
    assert json.loads(profile.taste_features) == {}
    assert await MemoryService(db).active_blocklist(cold.session_id) == set()


async def test_heavy_cohort_carries_the_captured_blocklist(db):
    heavy = _by_name(await materialize(db))["heavy"]
    blocklist = await MemoryService(db).active_blocklist(heavy.session_id)
    assert len(blocklist) == _HEAVY_BLOCKLIST_SIZE
    assert ("tokyo tefutefu", "ao") in blocklist
    features = json.loads((await _profile(db, heavy.session_id)).taste_features)
    assert "TOKYO TEFUTEFU" in features["artists_core"]
    assert "j-rock" in features["genres"]


async def test_contradictory_cohort_is_a_prompt_set_on_its_own_session(db):
    """Contradiction is a property of the message, so the cohort reuses the
    niche profile under its own session and is defined by its prompt group."""
    cohorts = _by_name(await materialize(db))
    contradictory = cohorts["contradictory"]
    assert contradictory.prompt_set == "contradictory"
    assert contradictory.profile.name == "niche_brpt"
    assert contradictory.session_id != cohorts["niche_brpt"].session_id


async def test_teardown_removes_every_trace(db):
    cohorts = await materialize(db)
    # A stray write (e.g. a turn run without NO_PERSIST) goes with the fixtures.
    conversation = Conversation(session_id=cohorts[0].session_id)
    db.add(conversation)
    await db.flush()
    db.add(Message(conversation_id=conversation.id, role="user", content="stray"))
    db.add(
        Recommendation(
            session_id=cohorts[0].session_id,
            source="deezer",
            title="Stray",
            artist="Stray",
            title_key="stray",
            artist_key="stray",
            external_url="https://example.invalid",
        )
    )
    await db.commit()

    await teardown(db)

    for model in (UserProfile, SeenTrack, Conversation, Recommendation):
        assert await _campaign_rows(db, model) == 0
    messages = (await db.execute(select(func.count()).select_from(Message))).scalar_one()
    assert messages == 0
