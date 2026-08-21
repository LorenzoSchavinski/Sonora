"""§15 cohort fixtures: cohorts.json is the data, this is its loader and DB
lifecycle.

A cohort pairs a stored profile with a prompt group (see prompts.json) and is
materialised into a throwaway session, so a campaign re-run weeks later faces
the same starting state instead of whatever the dev DB drifted into. Campaign
turns run under NO_PERSIST and never grow this state; materialize is still a
full reset (delete then insert), and teardown removes every trace.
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
from app.models.recommendation import Recommendation
from app.models.seen_track import SeenTrack

_COHORTS_FILE = Path(__file__).with_name("cohorts.json")
# Namespaced so a fixture reset can never touch a real listener's session.
SESSION_PREFIX = "sonora-campaign-"


@dataclass(frozen=True)
class Profile:
    """One persona's stored state. seen_pairs are normalized (artist_key,
    title_key) pairs captured from the live session's active blocklist; the
    display forms were never logged, so the key stands in for both — only the
    keys are read anywhere on the v2 path."""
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
    def session_id(self) -> str:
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
    """Reset every campaign session to exactly the fixture data."""
    cohorts = load_cohorts()
    await _delete_sessions(db, [c.session_id for c in cohorts])
    for cohort in cohorts:
        profile = cohort.profile
        db.add(
            UserProfile(
                session_id=cohort.session_id,
                profile_text=profile.profile_text,
                display_text=profile.display_text,
                taste_features=json.dumps(profile.taste_features, ensure_ascii=False),
            )
        )
        for artist_key, title_key in profile.seen_pairs:
            db.add(
                SeenTrack(
                    session_id=cohort.session_id,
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
    """Remove every campaign session's rows across all touched tables."""
    await _delete_sessions(db, [c.session_id for c in load_cohorts()])
    await db.commit()


async def _delete_sessions(db: AsyncSession, session_ids: list[str]) -> None:
    conversation_ids = (
        (
            await db.execute(
                select(Conversation.id).where(Conversation.session_id.in_(session_ids))
            )
        )
        .scalars()
        .all()
    )
    if conversation_ids:
        await db.execute(
            delete(Message).where(Message.conversation_id.in_(conversation_ids))
        )
    for model in (Feedback, Recommendation, SeenTrack, Conversation, UserProfile):
        await db.execute(delete(model).where(model.session_id.in_(session_ids)))
