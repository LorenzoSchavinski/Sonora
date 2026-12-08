"""Stand-ins and builders shared by the profile edit, confirm, rewrite and
service tests.

Not a test file itself — pytest never collects `_`-prefixed modules.
"""
from datetime import datetime, timezone

from app.models.conversation import Conversation, Message
from app.models.profile import UserProfile
from app.models.profile_proposal import ProfileProposal
from app.models.recommendation import Recommendation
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

    async def generate_json(self, messages, temperature, max_tokens=None, *, response_format=None):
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


async def commit_user(session_factory, user_id: str) -> str:
    """A committed User row: a generation job runs on its own session and cannot
    see what the test session has only flushed."""
    async with session_factory() as session:
        session.add(User(id=user_id, email=f"{user_id}@test", password_hash="x"))
        await session.commit()
    return user_id


async def rock_profile(db, user_id: str, **fields) -> UserProfile:
    """A version-1 profile whose summary is one line of rock, any field overridden."""
    await ensure_user(db, user_id)
    return UserProfile(
        user_id=user_id,
        **{"profile_text": "likes rock", "display_text": "rock", **fields},
    )


async def delivered_reply(
    db,
    profile_id: int,
    tracks: list[dict],
    *,
    content: str = "reply",
    conversation_id: int | None = None,
) -> tuple[Message, list[Recommendation]]:
    """One assistant reply and the recommendation rows hanging off it, as a turn
    leaves them: the route writes the message and the outbox writes the rows.
    Without a chat it gets a new one, so callers never share one by accident."""
    memory = MemoryService(db)
    if conversation_id is None:
        conversation = Conversation(profile_id=profile_id)
        db.add(conversation)
        await db.flush()
        conversation_id = conversation.id
    message = await memory.save_assistant_message(conversation_id, content)
    return message, await memory.save_recommendations(profile_id, message.id, tracks)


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
    _, recs = await delivered_reply(
        db,
        profile_id,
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
    memory = MemoryService(db)
    for rec in recs:
        await memory.record_feedback(profile_id, rec.id, "positive")
    await db.flush()
