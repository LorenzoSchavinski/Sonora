"""Per-request count of LLM role fallback activations (OWNER-13), for the §15
funnel.

A ContextVar rather than a return value: the three stages that can fall back
(planner, proposer, responder) each degrade through a different type, and
threading a "did we fall back" flag through all of them would touch far more
surface than the mechanism is worth. Every stage runs inside the request's own
task, which gets its own copy of the context, so counts never leak sideways
between concurrent turns; `reset_fallback_counts` is what keeps them from
carrying forward between two turns served by the SAME task.
"""
from contextvars import ContextVar

from app.llm.roles import FallbackRole

_FUNNEL_PREFIX = "llm_fallback_"

_activations: ContextVar[dict[str, int]] = ContextVar(
    "llm_fallback_activations", default={}
)


def record_fallback(role: FallbackRole) -> None:
    """Count one activation of `role`'s fallback provider for this request.

    Rebinds a fresh dict instead of mutating: the ContextVar's default object
    is shared process-wide, and a copied context shares the values it holds, so
    an in-place update would leak counts into unrelated requests.
    """
    key = f"{_FUNNEL_PREFIX}{role}"
    counts = _activations.get()
    _activations.set({**counts, key: counts.get(key, 0) + 1})


def reset_fallback_counts() -> None:
    """Drop this task's counters, at the start of a turn.

    The per-task context copy separates turns that run CONCURRENTLY, and nothing
    more: two turns served one after the other by the same task share a context,
    so without this the second one's §15 funnel would bill it for the first
    one's fallbacks.
    """
    _activations.set({})


def fallback_counts() -> dict[str, int]:
    """This request's `llm_fallback_<role>` counters, for folding into the §15
    funnel. Empty on a request where nothing fell back — omit-when-zero, like
    the degraded keys."""
    return dict(_activations.get())
