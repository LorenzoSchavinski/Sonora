import logging
from functools import lru_cache
from typing import Callable, Literal

from app.config import ReasoningEffort, Settings, get_settings
from app.llm.base import LLMProvider
from app.llm.gemini import GeminiProvider
from app.llm.groq import GroqProvider
from app.llm.openai_compatible import OpenAICompatibleProvider
from app.llm.vercel import VercelProvider

logger = logging.getLogger(__name__)

# One vocabulary for both primary and fallback assignments; every role may
# configure a fallback provider+model.
Role = Literal["planner", "proposer", "profile", "responder"]

_PROVIDERS: dict[str, type[OpenAICompatibleProvider]] = {
    "gemini": GeminiProvider,
    "groq": GroqProvider,
    "vercel": VercelProvider,
}

# The credential each registered provider reads at construction. Beside the
# registry so the startup check derives it instead of hand-maintaining a list.
_PROVIDER_KEYS: dict[str, Callable[[Settings], str | None]] = {
    "gemini": lambda s: s.GOOGLE_AI_STUDIO_API_KEY,
    "groq": lambda s: s.GROQ_API_KEY,
    "vercel": lambda s: s.AI_GATEWAY_API_KEY,
}


def provider_key_configured(provider_name: str) -> bool:
    """Whether the credential a registered provider needs is set."""
    if provider_name not in _PROVIDER_KEYS:
        raise ValueError(
            f"Unknown LLM provider {provider_name!r}; "
            f"expected one of {sorted(_PROVIDER_KEYS)}"
        )
    return bool(_PROVIDER_KEYS[provider_name](get_settings()))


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


def _reasoning_effort(settings: Settings, role: Role) -> ReasoningEffort | None:
    match role:
        case "planner":
            return settings.PLANNER_REASONING_EFFORT
        case "proposer":
            return settings.PROPOSER_REASONING_EFFORT
        case "profile":
            return settings.PROFILE_REASONING_EFFORT
        case "responder":
            return settings.RESPONDER_REASONING_EFFORT
        case _:
            raise ValueError(
                f"Unknown role {role!r}; expected one of {sorted(Role.__args__)}"
            )


def role_assignment() -> dict[str, tuple[str, str]]:
    """Resolved (provider, model) for every role, in declaration order. The single
    resolution, so a timing is always attributable to the model behind it."""
    settings = get_settings()
    return {role: _assignment(settings, role) for role in Role.__args__}


def validate_primary_assignment(role: Role) -> tuple[str, str]:
    """Validate the configured primary provider and model for a role."""
    provider_name, model = _assignment(get_settings(), role)
    if not provider_name or not model:
        raise ValueError(
            f"Incomplete LLM primary assignment for role {role!r}: "
            f"{role.upper()}_PROVIDER and {role.upper()}_MODEL must both be set"
        )
    if provider_name == "groq" and model == "llama-3.3-70b-versatile":
        raise ValueError(
            f"Retired LLM model {model!r} for provider {provider_name!r} "
            f"configured for role {role!r}"
        )
    if provider_name not in _PROVIDERS:
        raise ValueError(
            f"Unknown LLM provider {provider_name!r} for role {role!r}; "
            f"expected one of {sorted(_PROVIDERS)}"
        )
    return provider_name, model


def _fallback_setting(settings: Settings, role: Role) -> tuple[str, str]:
    match role:
        case "planner":
            return settings.PLANNER_FALLBACK_PROVIDER, settings.PLANNER_FALLBACK_MODEL
        case "proposer":
            return settings.PROPOSER_FALLBACK_PROVIDER, settings.PROPOSER_FALLBACK_MODEL
        case "profile":
            return settings.PROFILE_FALLBACK_PROVIDER, settings.PROFILE_FALLBACK_MODEL
        case "responder":
            return settings.RESPONDER_FALLBACK_PROVIDER, settings.RESPONDER_FALLBACK_MODEL
        case _:
            raise ValueError(
                f"Unknown fallback role {role!r}; "
                f"expected one of {sorted(Role.__args__)}"
            )


def _fallback_reasoning_effort(settings: Settings, role: Role) -> ReasoningEffort | None:
    match role:
        case "planner":
            return settings.PLANNER_FALLBACK_REASONING_EFFORT
        case "proposer":
            return settings.PROPOSER_FALLBACK_REASONING_EFFORT
        case "profile":
            return settings.PROFILE_FALLBACK_REASONING_EFFORT
        case "responder":
            return settings.RESPONDER_FALLBACK_REASONING_EFFORT
        case _:
            raise ValueError(
                f"Unknown fallback role {role!r}; "
                f"expected one of {sorted(Role.__args__)}"
            )


@lru_cache(maxsize=4)
def get_llm_for_role(role: Role) -> LLMProvider:
    """Provider+model bound to a pipeline role. Failover to <ROLE>_FALLBACK_* is a
    separate opt-in call the caller makes only once this one has failed."""
    provider_name, model = validate_primary_assignment(role)
    return _PROVIDERS[provider_name](
        model, reasoning_effort=_reasoning_effort(get_settings(), role)
    )


def fallback_assignment(role: Role) -> tuple[str, str] | None:
    """The role's configured fallback provider+model, or None when unset. Raises at
    startup for a half-configured pair or an unregistered provider name."""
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


@lru_cache(maxsize=4)
def get_fallback_llm_for_role(role: Role) -> LLMProvider | None:
    """The role's fallback provider+model, or None when none is configured. Lazy, so
    a missing API key fails inside the caller's guard, not at process start."""
    assignment = fallback_assignment(role)
    if assignment is None:
        logger.info("No fallback LLM configured for role %r", role)
        return None
    provider_name, model = assignment
    return _PROVIDERS[provider_name](
        model, reasoning_effort=_fallback_reasoning_effort(get_settings(), role)
    )
