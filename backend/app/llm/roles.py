from functools import lru_cache
from typing import Callable, Literal

from app.config import Settings, get_settings
from app.llm.base import LLMProvider
from app.llm.gemini import GeminiProvider
from app.llm.groq import GroqProvider

Role = Literal["planner", "proposer", "profile", "responder"]

# Roles that can fall back to a second provider (OWNER-13). `profile` is absent
# on purpose: its call sites retry blindly, with no outage/bad-answer split to
# decide on, so there is nowhere honest to hang a fallback attempt.
FallbackRole = Literal["planner", "proposer", "responder"]

_PROVIDERS: dict[str, Callable[[str], LLMProvider]] = {
    "gemini": GeminiProvider,
    "groq": GroqProvider,
}


def _assignment(settings: Settings, role: Role) -> tuple[str, str]:
    match role:
        case "planner":
            return settings.PLANNER_PROVIDER, settings.PLANNER_MODEL
        case "proposer":
            return settings.PROPOSER_PROVIDER, settings.PROPOSER_MODEL
        case "profile":
            return settings.PROFILE_PROVIDER, settings.PROFILE_MODEL
        case "responder":
            return settings.RESPONDER_PROVIDER, settings.RESPONDER_MODEL
        case _:
            raise ValueError(
                f"Unknown role {role!r}; expected one of {sorted(Role.__args__)}"
            )


def _fallback_setting(settings: Settings, role: FallbackRole) -> tuple[str, str]:
    match role:
        case "planner":
            return settings.PLANNER_FALLBACK_PROVIDER, settings.PLANNER_FALLBACK_MODEL
        case "proposer":
            return settings.PROPOSER_FALLBACK_PROVIDER, settings.PROPOSER_FALLBACK_MODEL
        case "responder":
            return settings.RESPONDER_FALLBACK_PROVIDER, settings.RESPONDER_FALLBACK_MODEL
        case _:
            raise ValueError(
                f"Unknown fallback role {role!r}; "
                f"expected one of {sorted(FallbackRole.__args__)}"
            )


@lru_cache(maxsize=4)
def get_llm_for_role(role: Role) -> LLMProvider:
    """Provider+model bound to a v2 pipeline role, per the benchmark assignment.

    The primary binding: swapping a role to another model or provider is a
    config change (<ROLE>_PROVIDER / <ROLE>_MODEL in .env). Failover to
    <ROLE>_FALLBACK_* is a separate, opt-in call (get_fallback_llm_for_role) the
    caller makes only once this one has failed with an outage.
    """
    provider_name, model = _assignment(get_settings(), role)
    factory = _PROVIDERS.get(provider_name)
    if factory is None:
        raise ValueError(
            f"Unknown LLM provider {provider_name!r} for role {role!r}; "
            f"expected one of {sorted(_PROVIDERS)}"
        )
    return factory(model)


def fallback_assignment(role: FallbackRole) -> tuple[str, str] | None:
    """The role's configured fallback provider+model, or None when unset.

    Raises ValueError for a half-configured pair or a provider name that is not
    registered: a fallback that could never be constructed is a config error,
    and discovering it during an outage — the one moment it exists for — is
    the worst possible time. Called at startup so it surfaces there instead.
    """
    provider_name, model = _fallback_setting(get_settings(), role)
    if not provider_name and not model:
        return None
    if not provider_name or not model:
        raise ValueError(
            f"Incomplete LLM fallback for role {role!r}: "
            f"{role.upper()}_FALLBACK_PROVIDER and {role.upper()}_FALLBACK_MODEL "
            "must both be set, or both be empty"
        )
    if provider_name not in _PROVIDERS:
        raise ValueError(
            f"Unknown LLM fallback provider {provider_name!r} for role {role!r}; "
            f"expected one of {sorted(_PROVIDERS)}"
        )
    return provider_name, model


@lru_cache(maxsize=3)
def get_fallback_llm_for_role(role: FallbackRole) -> LLMProvider | None:
    """The role's fallback provider+model, or None when none is configured.

    Constructed lazily rather than at startup: a fallback naming a provider
    whose API key is absent should fail like the outage it is — callers acquire
    it inside their guard, exactly as they do the primary — instead of taking
    the process down over a path that may never run. An unknown provider *name*
    is a different matter and is caught at startup by fallback_assignment; no
    key is needed to tell that one is wrong.
    """
    assignment = fallback_assignment(role)
    if assignment is None:
        return None
    provider_name, model = assignment
    return _PROVIDERS[provider_name](model)
