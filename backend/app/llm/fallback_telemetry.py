"""Per-request LLM tallies: role fallback activations and length truncations.

ContextVars rather than return values: the provider that truncates sits several
layers below the stage that called it.
"""
from contextvars import ContextVar
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # Type-only: importing roles here would cycle back through the providers
    # that import this module to count truncations.
    from app.llm.roles import Role

_FALLBACK_PREFIX = "llm_fallback_"
_TRUNCATION_KEY = "llm_truncated_length"

_activations: ContextVar[dict[str, int]] = ContextVar(
    "llm_fallback_activations", default={}
)

_truncations: ContextVar[int] = ContextVar("llm_length_truncations", default=0)


def record_fallback(role: "Role") -> None:
    """Count one activation of `role`'s fallback provider for this request. Rebinds
    a fresh dict, since the ContextVar's default is shared process-wide."""
    key = f"{_FALLBACK_PREFIX}{role}"
    counts = _activations.get()
    _activations.set({**counts, key: counts.get(key, 0) + 1})


def record_truncation() -> None:
    """Count one finish_reason=length completion for this request."""
    _truncations.set(_truncations.get() + 1)


def reset_fallback_counts() -> None:
    """Drop this task's counters at the start of a turn: the per-task context copy
    separates concurrent turns only, not two turns served back to back."""
    _activations.set({})
    _truncations.set(0)


def fallback_counts() -> dict[str, int]:
    """This request's `llm_fallback_<role>` counters. Empty when nothing fell
    back — omit-when-zero, like the degraded keys."""
    return dict(_activations.get())


def truncation_counts() -> dict[str, int]:
    """This request's `llm_truncated_length` counter, shaped like
    fallback_counts() so every drain site folds the two identically."""
    count = _truncations.get()
    return {_TRUNCATION_KEY: count} if count else {}


def drain_counts() -> dict[str, int]:
    """Read and clear both request tallies in one ownership operation."""
    counts = {**fallback_counts(), **truncation_counts()}
    reset_fallback_counts()
    return counts
