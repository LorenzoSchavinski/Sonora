"""Per-role LLM fallback resolution: a half-configured fallback pair is a
config error, and a role only reaches its fallback once the primary has
already failed.
"""
import pytest

from app.config import Settings
from app.llm import roles
from app.llm.fallback_telemetry import fallback_counts
from app.llm.roles import fallback_assignment, get_fallback_llm_for_role, get_llm_for_role
from app.models.profile import UserProfile
from app.services import profile_service
from tests._profile_helpers import ensure_user

FALLBACK_ROLES = ("planner", "proposer", "profile", "responder")


class _RecordingProvider:
    """A registered provider that records the model it was constructed with,
    so resolution can be asserted without a real API key."""

    def __init__(self, model: str):
        self.model = model


@pytest.fixture
def fallback_config(monkeypatch):
    """Settings for the role bindings with every fallback key unset unless a
    test overrides it, so no ambient .env decides what these assert.

    Both resolvers are lru_cached per role, so both caches drop on either side
    of the test to stop one test's provider leaking into the next.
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
        get_llm_for_role.cache_clear()
        get_fallback_llm_for_role.cache_clear()
        return settings

    yield install
    get_llm_for_role.cache_clear()
    get_fallback_llm_for_role.cache_clear()


def test_a_half_configured_pair_is_a_config_error(fallback_config):
    """A fallback pair is both-or-neither: half-set would leave a role that
    thinks it has a safety net but silently falls back to nothing."""
    fallback_config(RESPONDER_FALLBACK_PROVIDER="recording", RESPONDER_FALLBACK_MODEL="")
    with pytest.raises(ValueError, match="Incomplete LLM fallback"):
        fallback_assignment("responder")


# --- the profile stage's use of it -------------------------------------------


class _FailingLLM:
    async def generate_json(self, _messages, temperature, max_tokens=2048, *, response_format=None):
        raise RuntimeError("provider down")


class _ProposingLLM:
    async def generate_json(self, _messages, temperature, max_tokens=2048, *, response_format=None):
        return {"added": ["now likes jazz"], "removed": []}


async def test_the_profile_proposal_reaches_its_fallback(db, monkeypatch):
    """The fallback is only used after the primary has failed: the proposal the
    secondary could have written must not be lost to the apology reply, and
    the primary must have been given the chance first."""
    monkeypatch.setattr(profile_service, "get_llm_for_role", lambda _role: _FailingLLM())
    monkeypatch.setattr(
        profile_service, "get_fallback_llm_for_role", lambda _role: _ProposingLLM()
    )
    await ensure_user(db, "profile-fallback")
    profile = UserProfile(user_id="profile-fallback", profile_text="likes rock", display_text="rock")
    db.add(profile)
    await db.flush()

    update = await profile_service.update_from_feedback(
        db, profile.id, "agora curto jazz"
    )

    assert dict(update.values) == {"display_text": "rock\nnow likes jazz"}
    assert update.diff.added == ("now likes jazz",)
    assert fallback_counts() == {"llm_fallback_profile": 1}
