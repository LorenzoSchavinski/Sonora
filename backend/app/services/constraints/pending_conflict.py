"""The avoid term a chat was just asked about, held for its next turn only.
Process-local and lost on restart, which costs nothing but asking again."""
import re

# Bilingual answer cues; a refusal anywhere in the message wins over consent.
YES_CUES = frozenset(
    {"sim", "quero", "pode", "manda", "isso", "claro", "yes", "sure", "yeah", "go"}
)
NO_CUES = frozenset({"não", "nao", "deixa", "esquece", "no", "nope", "skip"})
_WORDS = re.compile(r"\w+")

# One term per chat: a new question replaces the old one, and a "sim" in another
# chat answers nothing.
_pending: dict[tuple[int, int], str] = {}


def remember(profile_id: int, conversation_id: int, term: str) -> None:
    _pending[(profile_id, conversation_id)] = term


def take(profile_id: int, conversation_id: int) -> str | None:
    """Pop the chat's pending term, so it never outlives the next turn."""
    return _pending.pop((profile_id, conversation_id), None)


def confirms(message: str) -> bool:
    words = set(_WORDS.findall(message.lower()))
    return not (words & NO_CUES) and bool(words & YES_CUES)
