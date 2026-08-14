import logging
from typing import AsyncIterator

from openai import AsyncOpenAI

from app.config import get_settings
from app.llm.base import LLMMessage, LLMProvider, LLMResponse

logger = logging.getLogger(__name__)

SAMBANOVA_BASE_URL = "https://api.sambanova.ai/v1"


class SambanovaProvider(LLMProvider):
    """SambaNova Cloud LLM provider (Meta-Llama-3.3-70B-Instruct by default). Uses OpenAI-compatible API."""

    def __init__(self, model: str | None = None, *, api_key: str):
        if not api_key:
            raise ValueError("SambanovaProvider requires a non-empty api_key")
        settings = get_settings()
        self._client = AsyncOpenAI(
            api_key=api_key,
            base_url=SAMBANOVA_BASE_URL,
        )
        # Factory passes a phase-specific model (e.g. SAMBANOVA_PROFILE_MODEL for
        # profile generation). Falls back to the default chat model otherwise.
        self._model_name = model or settings.SAMBANOVA_MODEL
        self._reasoning_effort = (settings.SAMBANOVA_REASONING_EFFORT or "").strip()

    def _maybe_reasoning_kwargs(self) -> dict:
        """Pass reasoning_effort via extra_body for gpt-oss-* models only.

        DeepSeek-V3.2 (profile-gen path) may not accept this param, so
        gate on model name.
        """
        if not self._reasoning_effort:
            return {}
        if "gpt-oss" not in (self._model_name or "").lower():
            return {}
        return {"extra_body": {"reasoning_effort": self._reasoning_effort}}

    def _build_messages(self, messages: list[LLMMessage]) -> list[dict]:
        return [{"role": msg.role, "content": msg.content} for msg in messages]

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

    async def stream(
        self,
        messages: list[LLMMessage],
        temperature: float = 0.7,
        max_tokens: int = 2048,
    ) -> AsyncIterator[str]:
        stream = await self._client.chat.completions.create(
            model=self._model_name,
            messages=self._build_messages(messages),
            temperature=temperature,
            max_tokens=max_tokens,
            stream=True,
            **self._maybe_reasoning_kwargs(),
        )

        async for chunk in stream:
            delta = chunk.choices[0].delta
            if delta.content:
                yield delta.content
