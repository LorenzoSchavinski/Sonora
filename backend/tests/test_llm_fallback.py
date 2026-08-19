"""Per-role LLM fallback resolution and its activation counter (OWNER-13).

The seam only: which provider a role falls back to, when that configuration is
an error, and how an activation reaches the §15 funnel. When each stage decides
to reach for it lives with that stage's failure policy (test_planner.py,
test_proposer.py, test_responder.py).
"""
import asyncio

import pytest

from app.config import Settings
from app.llm import roles
from app.llm.fallback_telemetry import (
    fallback_counts,
    record_fallback,
    reset_fallback_counts,
)
from app.llm.roles import fallback_assignment, get_fallback_llm_for_role

FALLBACK_ROLES = ("planner", "proposer", "responder")


class _RecordingProvider:
    """A registered provider that records the model it was constructed with,
    so resolution can be asserted without a real API key."""

    def __init__(self, model: str):
        self.model = model


@pytest.fixture
def fallback_config(monkeypatch):
    """Install a Settings for the role bindings, with every fallback key
    explicitly unset unless the test overrides it — an ambient .env must not
    decide what these assert.

    The resolver is lru_cached per role, so the cache is dropped on both sides
    of the test — otherwise one test's provider leaks into the next.
    """
    unset = {
        f"{role.upper()}_FALLBACK_{half}": ""
        for role in FALLBACK_ROLES
        for half in ("PROVIDER", "MODEL")
    }

    def install(**overrides) -> Settings:
        settings = Settings(**{**unset, **overrides})
        monkeypatch.setattr(roles, "get_settings", lambda: settings)
        monkeypatch.setitem(roles._PROVIDERS, "recording", _RecordingProvider)
        get_fallback_llm_for_role.cache_clear()
        return settings

    yield install
    get_fallback_llm_for_role.cache_clear()


# --- resolution --------------------------------------------------------------

@pytest.mark.parametrize("role", FALLBACK_ROLES)
def test_the_shipped_default_leaves_every_role_without_a_fallback(role, fallback_config):
    """Unset is off: the mechanism adds nothing until a bakeoff picks a model."""
    fallback_config()
    assert fallback_assignment(role) is None
    assert get_fallback_llm_for_role(role) is None


def test_a_configured_fallback_resolves_to_that_provider_and_model(fallback_config):
    fallback_config(
        PLANNER_FALLBACK_PROVIDER="recording", PLANNER_FALLBACK_MODEL="some-model"
    )
    assert fallback_assignment("planner") == ("recording", "some-model")
    llm = get_fallback_llm_for_role("planner")
    assert isinstance(llm, _RecordingProvider)
    assert llm.model == "some-model"


def test_roles_resolve_independently(fallback_config):
    """The per-role cache must not hand one role's provider to another."""
    fallback_config(
        PLANNER_FALLBACK_PROVIDER="recording", PLANNER_FALLBACK_MODEL="planner-model",
    )
    assert get_fallback_llm_for_role("planner").model == "planner-model"
    assert get_fallback_llm_for_role("proposer") is None


# --- config errors are loud --------------------------------------------------

def test_an_unregistered_provider_name_is_a_config_error(fallback_config):
    """Silently skipping it would leave a fallback that can never fire, found
    only during the outage it exists for."""
    fallback_config(
        PROPOSER_FALLBACK_PROVIDER="not-a-provider", PROPOSER_FALLBACK_MODEL="m"
    )
    with pytest.raises(ValueError, match="Unknown LLM fallback provider"):
        fallback_assignment("proposer")
    with pytest.raises(ValueError, match="Unknown LLM fallback provider"):
        get_fallback_llm_for_role("proposer")


@pytest.mark.parametrize("overrides", [
    {"RESPONDER_FALLBACK_PROVIDER": "recording", "RESPONDER_FALLBACK_MODEL": ""},
    {"RESPONDER_FALLBACK_PROVIDER": "", "RESPONDER_FALLBACK_MODEL": "some-model"},
])
def test_a_half_configured_pair_is_a_config_error(overrides, fallback_config):
    fallback_config(**overrides)
    with pytest.raises(ValueError, match="Incomplete LLM fallback"):
        fallback_assignment("responder")


def test_the_profile_role_has_no_fallback(fallback_config):
    """Its call sites retry blindly, with no outage/bad-answer split to hang a
    fallback attempt off — asking for one is a programming error, not a no-op."""
    fallback_config()
    with pytest.raises(ValueError, match="Unknown fallback role"):
        fallback_assignment("profile")


# --- activation counter ------------------------------------------------------
#
# Async so each case runs in its own task, which is also the isolation the
# mechanism relies on in production: one task per request, one set of counts.

async def test_activations_are_counted_per_role_and_absent_when_none():
    assert fallback_counts() == {}
    record_fallback("planner")
    record_fallback("responder")
    record_fallback("responder")
    assert fallback_counts() == {
        "llm_fallback_planner": 1,
        "llm_fallback_responder": 2,
    }


async def _record_planner_fallback() -> None:
    record_fallback("planner")


async def test_counts_do_not_leak_out_of_the_task_that_recorded_them():
    """A count that escaped its task would be billed to an unrelated turn's
    funnel — which is exactly what updating the ContextVar's dict in place
    instead of rebinding a fresh one would do."""
    await asyncio.create_task(_record_planner_fallback())
    assert fallback_counts() == {}


async def test_counts_do_not_carry_forward_between_turns_in_one_task():
    """The per-task context separates turns that run CONCURRENTLY and nothing
    more: two turns served one after the other share a context, so the second
    one's funnel would inherit the first one's activations."""
    record_fallback("planner")
    assert fallback_counts() == {"llm_fallback_planner": 1}

    reset_fallback_counts()
    assert fallback_counts() == {}

    record_fallback("responder")
    assert fallback_counts() == {"llm_fallback_responder": 1}
