import logging
import time
import importlib

from app.config import get_settings
from app.llm.base import LLMProvider

logger = logging.getLogger(__name__)

# Provider config: (setting_key for API key, import path, class name)
_PROVIDERS = {
    "sambanova": ("SAMBANOVA_API_KEY", "app.llm.sambanova", "SambanovaProvider"),
    "nvidia": ("NVIDIA_API_KEY", "app.llm.nvidia", "NvidiaProvider"),
    "huggingface": ("HUGGINGFACE_API_KEY", "app.llm.huggingface", "HuggingFaceProvider"),
}

_FALLBACK_ORDER = ["sambanova", "nvidia", "huggingface"]
COOLDOWN_SECONDS = 60
_cooldowns: dict[str, float] = {}  


def mark_provider_failed(provider_name: str) -> None:
    """Called by provider implementations when a request fails 
    Next call to get_llm_provider() within COOLDOWN_SECONDS will skip this provider.
    """
    _cooldowns[provider_name] = time.monotonic() + COOLDOWN_SECONDS
    logger.warning("LLM provider '%s' marked unhealthy for %ds", provider_name, COOLDOWN_SECONDS)


def _is_unhealthy(provider_name: str) -> bool:
    until = _cooldowns.get(provider_name)
    if until is None:
        return False
    if time.monotonic() >= until:
        _cooldowns.pop(provider_name, None)
        return False
    return True


def get_llm_provider(
    preferred: str | None = None,
    phase: str = "default",
) -> LLMProvider:
    """Factory function — returns the configured LLM provider, with fallback.

    Skips providers that are in cooldown

    `phase` lets callers request a phase-specific model.
    Only SambaNova does it today: `phase="profile"` swaps `SAMBANOVA_MODEL` for `SAMBANOVA_PROFILE_MODEL`
    (used during initial profile generation). Other providers ignore `phase`.

    """
    settings = get_settings()
    if preferred not in _PROVIDERS:
        preferred = settings.LLM_PROVIDER

    # Try preferred provider first, then fallbacks
    order = [preferred] + [p for p in _FALLBACK_ORDER if p != preferred]

    for provider_name in order:
        if provider_name not in _PROVIDERS:
            continue
        if _is_unhealthy(provider_name):
            logger.info("Skipping '%s' (in cooldown)", provider_name)
            continue
        key_attr, module_path, class_name = _PROVIDERS[provider_name]
        api_key = getattr(settings, key_attr, "")
        if api_key:
            if provider_name != preferred:
                logger.warning(f"{preferred} not available, falling back to {provider_name}")
            module = importlib.import_module(module_path)
            cls = getattr(module, class_name)
            # Per-phase model override: SambaNova profile-gen uses a different model.
            if provider_name == "sambanova" and phase == "profile":
                instance = cls(model=settings.SAMBANOVA_PROFILE_MODEL)
            else:
                instance = cls()
            # Tag instance so callers can report failures back to the circuit breaker
            instance.provider_name = provider_name  # type: ignore[attr-defined]
            return instance

    raise ValueError(
        "No LLM API key configured (or all in cooldown). Set at least one of: "
        "SAMBANOVA_API_KEY, NVIDIA_API_KEY, or HUGGINGFACE_API_KEY in .env"
    )
