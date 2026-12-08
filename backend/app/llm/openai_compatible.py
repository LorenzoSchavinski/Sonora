import logging
from dataclasses import dataclass
from typing import AsyncIterator

from openai import AsyncOpenAI

from app.config import ReasoningEffort, get_settings
from app.llm.base import LLMMessage, LLMProvider, LLMResponse
from app.llm.fallback_telemetry import record_truncation

logger = logging.getLogger(__name__)


@dataclass
class StreamMetadata:
    finish_reason: str | None = None
    usage: dict[str, int] | None = None


class _StreamIterator:
    def __init__(self, iterator: AsyncIterator[str], metadata: StreamMetadata):
        self._iterator = iterator
        self.metadata = metadata

    def __aiter__(self) -> "_StreamIterator":
        return self

    async def __anext__(self) -> str:
        return await self._iterator.__anext__()

    @property
    def finish_reason(self) -> str | None:
        return self.metadata.finish_reason

    @property
    def usage(self) -> dict[str, int] | None:
        return self.metadata.usage


def _usage(chunk) -> dict[str, int] | None:
    usage = getattr(chunk, "usage", None)
    if usage is None:
        return None
    values = {
        "prompt_tokens": getattr(usage, "prompt_tokens", None),
        "completion_tokens": getattr(usage, "completion_tokens", None),
    }
    return {name: value for name, value in values.items() if isinstance(value, int)}


class OpenAICompatibleProvider(LLMProvider):
    """Chat-completions provider for vendors exposing an OpenAI-compatible API;
    concrete providers supply their base URL, key and model."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        reasoning_effort: ReasoningEffort | None = None,
    ):
        if not api_key:
            raise ValueError(f"{type(self).__name__} requires a non-empty api_key")
        # max_retries=0 so the SDK's own retry doesn't stack under the callers'
        # explicit 429/5xx retry; the SDK's ~600s default timeout outlives any turn.
        self._client = AsyncOpenAI(
            api_key=api_key,
            base_url=base_url,
            max_retries=0,
            timeout=get_settings().LLM_TIMEOUT_SECONDS,
        )
        self._model_name = model
        self._reasoning_effort = reasoning_effort

    def _build_messages(self, messages: list[LLMMessage]) -> list[dict]:
        return [{"role": msg.role, "content": msg.content} for msg in messages]

    def _request_options(self, *, temperature: float, max_tokens: int) -> dict[str, object]:
        options: dict[str, object] = {"temperature": temperature, "max_tokens": max_tokens}
        if self._reasoning_effort is not None:
            options["reasoning_effort"] = self._reasoning_effort
        return options

    async def generate(
        self,
        messages: list[LLMMessage],
        temperature: float = 0.7,
        max_tokens: int = 2048,
        *,
        response_format: dict | None = None,
    ) -> LLMResponse:
        logger.info("llm_call provider=%s model=%s", self.__class__.__name__, self._model_name)
        if logger.isEnabledFor(logging.DEBUG):
            prompt_text = "\n".join(f"--- {m.role} ---\n{m.content}" for m in messages)
            logger.debug("llm_prompt provider=%s model=%s\n%s", self.__class__.__name__, self._model_name, prompt_text)
        request = {
            "model": self._model_name,
            "messages": self._build_messages(messages),
        }
        request.update(self._request_options(temperature=temperature, max_tokens=max_tokens))
        if response_format is not None:
            request["response_format"] = response_format
        response = await self._client.chat.completions.create(**request)

        choice = response.choices[0]
        # Downstream a truncated answer is just a JSON parse failure; this
        # warning is what separates "raise max_tokens" from a broken prompt.
        if choice.finish_reason == "length":
            record_truncation()
            logger.warning(
                "llm_truncated provider=%s model=%s finish_reason=length max_tokens=%d",
                self.__class__.__name__,
                self._model_name,
                max_tokens,
            )
        content = choice.message.content or ""
        logger.debug("llm_response provider=%s model=%s\n%s", self.__class__.__name__, self._model_name, content)
        usage = None
        if response.usage:
            usage = {
                "prompt_tokens": response.usage.prompt_tokens,
                "completion_tokens": response.usage.completion_tokens,
            }

        return LLMResponse(content=content, usage=usage)

    def stream(
        self,
        messages: list[LLMMessage],
        temperature: float = 0.7,
        max_tokens: int = 2048,
    ) -> AsyncIterator[str]:
        metadata = StreamMetadata()

        async def consume() -> AsyncIterator[str]:
            request = {
                "model": self._model_name,
                "messages": self._build_messages(messages),
                "stream": True,
                "stream_options": {"include_usage": True},
            }
            request.update(self._request_options(temperature=temperature, max_tokens=max_tokens))
            stream = await self._client.chat.completions.create(**request)
            truncated = False
            async for chunk in stream:
                if chunk_usage := _usage(chunk):
                    metadata.usage = chunk_usage
                choices = getattr(chunk, "choices", None) or []
                if not choices:
                    continue
                choice = choices[0]
                finish_reason = getattr(choice, "finish_reason", None)
                if finish_reason is not None:
                    metadata.finish_reason = finish_reason
                    if finish_reason == "length" and not truncated:
                        record_truncation()
                        truncated = True
                delta = getattr(choice, "delta", None)
                content = getattr(delta, "content", None) if delta else None
                if content:
                    yield content

        return _StreamIterator(consume(), metadata)
