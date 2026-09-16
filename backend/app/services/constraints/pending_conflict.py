"""The avoid term a session was just asked about, held for its next turn only.
Process-local and lost on restart, which costs nothing but asking again."""
import re

# Bilingual answer cues; a refusal anywhere in the message wins over consent.
YES_CUES = frozenset(
    {"sim", "quero", "pode", "manda", "isso", "claro", "yes", "sure", "yeah", "go"}
)
NO_CUES = frozenset({"não", "nao", "deixa", "esquece", "no", "nope", "skip"})
_WORDS = re.compile(r"\w+")

# One term per session: a new question replaces the old one.
_pending: dict[str, str] = {}


def remember(session_id: str, term: str) -> None:
    _pending[session_id] = term


def take(session_id: str) -> str | None:
    """Pop the session's pending term, so it never outlives the next turn."""
    return _pending.pop(session_id, None)


def confirms(message: str) -> bool:
    words = set(_WORDS.findall(message.lower()))
    return not (words & NO_CUES) and bool(words & YES_CUES)
