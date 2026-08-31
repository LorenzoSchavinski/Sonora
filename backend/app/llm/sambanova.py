import logging
from typing import AsyncIterator

from app.config import get_settings
from app.llm.base import LLMMessage, LLMResponse
from app.llm.fallback_telemetry import record_truncation
from app.llm.openai_compatible import (
    OpenAICompatibleProvider,
    StreamMetadata,
    _StreamIterator,
    _usage,
)

logger = logging.getLogger(__name__)

SAMBANOVA_BASE_URL = "https://api.sambanova.ai/v1"


class SambanovaProvider(OpenAICompatibleProvider):
    """SambaNova Cloud LLM provider (Meta-Llama-3.3-70B-Instruct by default). Uses OpenAI-compatible API."""

    def __init__(self, model: str | None = None, *, api_key: str):
        settings = get_settings()
        # The factory passes a phase-specific model; otherwise the default chat one.
        super().__init__(
            base_url=SAMBANOVA_BASE_URL,
            api_key=api_key,
            model=model or settings.SAMBANOVA_MODEL,
        )
        self._reasoning_effort = (settings.SAMBANOVA_REASONING_EFFORT or "").strip()

    def _maybe_reasoning_kwargs(self) -> dict:
        """Pass reasoning_effort via extra_body for gpt-oss-* models only, since
        the profile-gen model may reject the param."""
        if not self._reasoning_effort:
            return {}
        if "gpt-oss" not in (self._model_name or "").lower():
            return {}
        return {"extra_body": {"reasoning_effort": self._reasoning_effort}}

    async def generate(
        self,
        messages: list[LLMMessage],
        temperature: float = 0.7,
        max_tokens: int = 2048,
        *,
        response_format: dict | None = None,
    ) -> LLMResponse:
        logger.info("llm_call provider=%s model=%s", self.__class__.__name__, self._model_name)
        request_kwargs = self._maybe_reasoning_kwargs()
        if response_format is not None:
            request_kwargs["response_format"] = response_format
        response = await self._client.chat.completions.create(
            model=self._model_name,
            messages=self._build_messages(messages),
            temperature=temperature,
            max_tokens=max_tokens,
            **request_kwargs,
        )

        finish = response.choices[0].finish_reason
        if finish == "length":
            record_truncation()
        usage_obj = getattr(response, "usage", None)
        completion_tokens = getattr(usage_obj, "completion_tokens", None) if usage_obj else None
        logger.info("llm_done finish_reason=%s completion_tokens=%s", finish, completion_tokens)
        content = response.choices[0].message.content or ""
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
            stream = await self._client.chat.completions.create(
                model=self._model_name,
                messages=self._build_messages(messages),
                temperature=temperature,
                max_tokens=max_tokens,
                stream=True,
                stream_options={"include_usage": True},
                **self._maybe_reasoning_kwargs(),
            )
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
