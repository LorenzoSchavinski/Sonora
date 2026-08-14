import time
from functools import lru_cache
from typing import AsyncIterator

from app.config import get_settings
from app.llm.base import LLMMessage, LLMProvider, LLMResponse
from app.llm.huggingface import HuggingFaceProvider
from app.llm.nvidia import NvidiaProvider
from app.llm.sambanova import SambanovaProvider

# 5-minute cooldown after a provider raises. Module-level so it persists
# across get_llm_provider() calls within the same process.
_COOLDOWN_SECONDS = 300
_cooled_down_until: dict[str, float] = {}


class LLMFallbackChain(LLMProvider):
    """Ordered chain of LLM providers with per-provider 5-min cooldown.
    On each call iterates the chain, skips cooled-down providers, and tries the first
    eligible one. Any exception trips a cooldown for that provider.
    """
    def __init__(self, entries: list[tuple[str, LLMProvider]]):
        if not entries:
            raise ValueError(
                "No LLM API key configured. Set at least one of: "
                "SAMBANOVA_API_KEY_1, SAMBANOVA_API_KEY_2, SAMBANOVA_API_KEY_3, "
                "HUGGINGFACE_API_KEY, NVIDIA_API_KEY in .env"
            )
        self._entries = entries

    def _eligible(self, name: str, now: float) -> bool:
        return _cooled_down_until.get(name, 0.0) <= now

    def _trip(self, name: str, reason: str, next_name: str | None) -> None:
        _cooled_down_until[name] = time.time() + _COOLDOWN_SECONDS
        tail = f" Trying {next_name} next." if next_name else " No fallback left."
        print(
            f"[llm-chain] provider={name} failed ({reason}), "
            f"cooling down for {_COOLDOWN_SECONDS}s.{tail}",
            flush=True,
        )

    def _exhausted(self, attempt_reasons: dict[str, str]) -> RuntimeError:
        now = time.time()
        parts: list[str] = []
        for name, _ in self._entries:
            if name in attempt_reasons:
                parts.append(f"{name} (failed: {attempt_reasons[name]})")
            elif _cooled_down_until.get(name, 0.0) > now:
                parts.append(f"{name} (cooldown)")
            else:
                parts.append(f"{name} (skipped)")
        summary = ", ".join(parts)
        print(f"[llm-chain] all providers exhausted: {summary}", flush=True)
        return RuntimeError(f"All LLM providers exhausted: {summary}")

    async def _call(self, method_name: str, *args, **kwargs):
        now = time.time()
        eligible = [(name, p) for name, p in self._entries if self._eligible(name, now)]
        attempt_reasons: dict[str, str] = {}
        for idx, (name, provider) in enumerate(eligible):
            try:
                return await getattr(provider, method_name)(*args, **kwargs)
            except Exception as exc:
                reason = f"{type(exc).__name__}: {exc}"
                attempt_reasons[name] = reason
                next_name = eligible[idx + 1][0] if idx + 1 < len(eligible) else None
                self._trip(name, reason, next_name)
                continue
        raise self._exhausted(attempt_reasons)

    async def generate(
        self,
        messages: list[LLMMessage],
        temperature: float = 0.7,
        max_tokens: int = 2048,
        *,
        response_format: dict | None = None,
    ) -> LLMResponse:
        return await self._call(
            "generate",
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
        )

    async def generate_json(
        self,
        messages: list[LLMMessage],
        temperature: float = 0.3,
        max_tokens: int = 2048,
    ) -> dict:
        return await self._call("generate_json", messages, temperature=temperature, max_tokens=max_tokens)

    async def stream(
        self,
        messages: list[LLMMessage],
        temperature: float = 0.7,
        max_tokens: int = 2048,
    ) -> AsyncIterator[str]:
        now = time.time()
        eligible = [(name, p) for name, p in self._entries if self._eligible(name, now)]
        attempt_reasons: dict[str, str] = {}
        iterator: AsyncIterator[str] | None = None
        for idx, (name, provider) in enumerate(eligible):
            try:
                iterator = provider.stream(messages, temperature=temperature, max_tokens=max_tokens)
                break
            except Exception as exc:
                reason = f"{type(exc).__name__}: {exc}"
                attempt_reasons[name] = reason
                next_name = eligible[idx + 1][0] if idx + 1 < len(eligible) else None
                self._trip(name, reason, next_name)
                continue
        if iterator is None:
            raise self._exhausted(attempt_reasons)
        async for chunk in iterator:
            yield chunk


@lru_cache(maxsize=4)
def _build_chain(phase: str) -> LLMFallbackChain:
    """Construct the chain in order: sn3, sn2, sn1, hf, nvidia.

    Phase only affects SambaNova: phase="profile" swaps SAMBANOVA_MODEL for
    SAMBANOVA_PROFILE_MODEL. Other providers ignore phase.

    Cached per phase: providers are stateless OpenAI client wrappers and
    settings load from .env once, so the chain can live for the process. The
    cooldown table lives at module scope, not on the chain, so caching does
    not interfere with provider-failure handling.
    """
    settings = get_settings()
    sn_model = settings.SAMBANOVA_PROFILE_MODEL if phase == "profile" else settings.SAMBANOVA_MODEL

    sn_keys = [
        ("sambanova-3", settings.SAMBANOVA_API_KEY_3),
        ("sambanova-2", settings.SAMBANOVA_API_KEY_2),
        ("sambanova-1", settings.SAMBANOVA_API_KEY_1),
    ]

    entries: list[tuple[str, LLMProvider]] = []
    for name, key in sn_keys:
        if key:
            entries.append((name, SambanovaProvider(model=sn_model, api_key=key)))
    if settings.HUGGINGFACE_API_KEY:
        entries.append(("huggingface", HuggingFaceProvider()))
    if settings.NVIDIA_API_KEY:
        entries.append(("nvidia", NvidiaProvider()))

    return LLMFallbackChain(entries)


def get_llm_provider(phase: str = "default") -> LLMProvider:
    return _build_chain(phase)
