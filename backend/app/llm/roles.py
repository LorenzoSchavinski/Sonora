from functools import lru_cache
from typing import Callable, Literal

from app.config import Settings, get_settings
from app.llm.base import LLMProvider
from app.llm.gemini import GeminiProvider
from app.llm.groq import GroqProvider

Role = Literal["planner", "proposer", "profile", "responder"]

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


@lru_cache(maxsize=4)
def get_llm_for_role(role: Role) -> LLMProvider:
    """Provider+model bound to a v2 pipeline role, per the benchmark assignment.

    No automatic failover: swapping a role to another model or provider is a
    config change (<ROLE>_PROVIDER / <ROLE>_MODEL in .env).
    """
    provider_name, model = _assignment(get_settings(), role)
    factory = _PROVIDERS.get(provider_name)
    if factory is None:
        raise ValueError(
            f"Unknown LLM provider {provider_name!r} for role {role!r}; "
            f"expected one of {sorted(_PROVIDERS)}"
        )
    return factory(model)
