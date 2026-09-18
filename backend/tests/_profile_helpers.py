"""Stand-ins and builders shared by the profile edit, confirm, rewrite and
service tests.

Not a test file itself — pytest never collects `_`-prefixed modules.
"""
from datetime import datetime, timezone

from app.models.profile import UserProfile
from app.models.profile_proposal import ProfileProposal
from app.models.user import User
from app.services.memory_service import MemoryService
from app.services.profile_diff import TASTE_LISTS

NO_MOVES = {name: {"add": [], "remove": []} for name in TASTE_LISTS}


def moves(**lists: dict) -> dict:
    """A features answer: the named lists' moves over an otherwise empty diff."""
    return {
        **NO_MOVES,
        **{name: {"add": [], "remove": [], **moved} for name, moved in lists.items()},
    }


class ScriptedLLM:
    """Profile-role stand-in: each outcome is an error to raise or a dict to
    serve, with the calls and prompts it was handed recorded."""

    def __init__(self, outcomes: list):
        self._outcomes = list(outcomes)
        self.calls = 0
        self.prompts: list = []

    async def generate_json(self, messages, temperature, max_tokens=None):
        self.calls += 1
        self.prompts.append(messages)
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


async def ensure_user(db, user_id: str) -> str:
    """Insert a User row for a test-chosen id, idempotent within one session."""
    if await db.get(User, user_id) is None:
        db.add(User(id=user_id, email=f"{user_id}@test", password_hash="x"))
        await db.flush()
    return user_id


async def rock_profile(db, user_id: str, **fields) -> UserProfile:
    """A version-1 profile whose summary is one line of rock, any field overridden."""
    await ensure_user(db, user_id)
    return UserProfile(
        user_id=user_id,
        **{"profile_text": "likes rock", "display_text": "rock", **fields},
    )


async def bank_window(db, profile_id: int, *, accepted: int, verdicts: int) -> None:
    """Changes already accepted and tracks already rated in the rewrite window."""
    for i in range(accepted):
        db.add(
            ProfileProposal(
                profile_id=profile_id,
                kind="chat",
                status="accepted",
                values="{}",
                expected_version=1,
                summary=f"change {i}",
                resolved_at=datetime.now(timezone.utc),
            )
        )
    memory = MemoryService(db)
    _, recs = await memory.save_assistant_message(
        profile_id,
        "reply",
        [
            {
                "title": f"Song {i}",
                "artist": "Rated Artist",
                "source": "deezer",
                "external_url": "https://example.com/t",
            }
            for i in range(verdicts)
        ],
    )
    for rec in recs:
        await memory.record_feedback(profile_id, rec.id, "positive")
    await db.flush()
