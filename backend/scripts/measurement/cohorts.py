"""Loader and DB lifecycle for the cohort fixtures in cohorts.json.

A cohort pairs a stored profile with a prompt group and lives in a throwaway
session, so a re-run starts from fixture state instead of a drifted dev DB.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.conversation import Conversation, Message
from app.models.feedback import Feedback
from app.models.profile import UserProfile
from app.models.profile_proposal import ProfileProposal
from app.models.recommendation import Recommendation
from app.models.seen_track import SeenTrack
from app.models.user import User

_COHORTS_FILE = Path(__file__).with_name("cohorts.json")
# Namespaced so a fixture reset can never touch a real listener's account.
SESSION_PREFIX = "sonora-campaign-"


@dataclass(frozen=True)
class Profile:
    """One persona's stored state; seen_pairs hold normalized keys, the only
    form the v2 path reads."""
    name: str
    profile_text: str
    display_text: str
    taste_features: dict
    seen_pairs: list[tuple[str, str]]


@dataclass(frozen=True)
class Cohort:
    name: str
    profile: Profile
    prompt_set: str  # a `group` value in prompts.json

    @property
    def user_id(self) -> str:
        return SESSION_PREFIX + self.name


def load_cohorts() -> list[Cohort]:
    data = json.loads(_COHORTS_FILE.read_text(encoding="utf-8"))
    profiles = {
        name: Profile(
            name=name,
            profile_text=raw["profile_text"],
            display_text=raw["display_text"],
            taste_features=raw["taste_features"],
            seen_pairs=[(artist, title) for artist, title in raw["seen_pairs"]],
        )
        for name, raw in data["profiles"].items()
    }
    return [
        Cohort(c["name"], profiles[c["profile"]], c["prompt_set"])
        for c in data["cohorts"]
    ]


async def materialize(db: AsyncSession) -> list[Cohort]:
    """Reset every campaign account to exactly the fixture data."""
    cohorts = load_cohorts()
    await _delete_users(db, [c.user_id for c in cohorts])
    for cohort in cohorts:
        profile = cohort.profile
        db.add(User(id=cohort.user_id, email=f"{cohort.user_id}@test", password_hash="x"))
        await db.flush()
        row = UserProfile(
            user_id=cohort.user_id,
            profile_text=profile.profile_text,
            display_text=profile.display_text,
            taste_features=json.dumps(profile.taste_features, ensure_ascii=False),
        )
        db.add(row)
        await db.flush()
        for artist_key, title_key in profile.seen_pairs:
            db.add(
                SeenTrack(
                    profile_id=row.id,
                    artist=artist_key,
                    title=title_key,
                    artist_key=artist_key,
                    title_key=title_key,
                    source="campaign_fixture",
                )
            )
    await db.commit()
    return cohorts


async def teardown(db: AsyncSession) -> None:
    """Remove every campaign account's rows across all touched tables."""
    await _delete_users(db, [c.user_id for c in load_cohorts()])
    await db.commit()


async def _delete_users(db: AsyncSession, user_ids: list[str]) -> None:
    profile_ids = (
        (
            await db.execute(
                select(UserProfile.id).where(UserProfile.user_id.in_(user_ids))
            )
        )
        .scalars()
        .all()
    )
    if not profile_ids:
        return
    conversation_ids = (
        (
            await db.execute(
                select(Conversation.id).where(Conversation.profile_id.in_(profile_ids))
            )
        )
        .scalars()
        .all()
    )
    if conversation_ids:
        await db.execute(
            delete(Message).where(Message.conversation_id.in_(conversation_ids))
        )
    # ProfileProposal before Conversation: a proposal references the chat it was
    # made in.
    for model in (Feedback, Recommendation, SeenTrack, ProfileProposal, Conversation):
        await db.execute(delete(model).where(model.profile_id.in_(profile_ids)))
    await db.execute(delete(UserProfile).where(UserProfile.id.in_(profile_ids)))
    await db.execute(delete(User).where(User.id.in_(user_ids)))
