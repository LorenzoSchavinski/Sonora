"""The avoid terms a chat was just asked about, held for its next turn only.
Process-local and lost on restart, which costs nothing but asking again."""
from dataclasses import dataclass

from app.services.planner import PlanFlags


@dataclass(frozen=True)
class AvoidConflict:
    """Every avoid term the request asked for, in profile order, with the request's
    flags and text, so one "yes" replays it with those terms lifted."""
    terms: tuple[str, ...]
    flags: PlanFlags
    message: str


# One question per chat: a new one replaces the old one, and a "sim" in another
# chat answers nothing.
_pending: dict[tuple[int, int], AvoidConflict] = {}


def remember(profile_id: int, conversation_id: int, conflict: AvoidConflict) -> None:
    _pending[(profile_id, conversation_id)] = conflict


def take(profile_id: int, conversation_id: int) -> AvoidConflict | None:
    """Pop the chat's pending question, so it never outlives the next turn."""
    return _pending.pop((profile_id, conversation_id), None)
