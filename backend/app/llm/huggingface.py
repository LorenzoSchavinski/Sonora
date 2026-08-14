import logging
from typing import AsyncIterator

from openai import AsyncOpenAI

from app.config import get_settings
from app.llm.base import LLMMessage, LLMProvider, LLMResponse

logger = logging.getLogger(__name__)

HUGGINGFACE_BASE_URL = "https://router.huggingface.co/v1"


class HuggingFaceProvider(LLMProvider):
    """HuggingFace Inference Providers LLM provider (Llama-3.1-8B-Instruct via Novita by default).

    Uses the OpenAI-compatible router at router.huggingface.co. Model strings include the
    provider suffix (e.g. ``meta-llama/Llama-3.1-8B-Instruct:novita``).
    """

    def __init__(self):
        settings = get_settings()
        self._client = AsyncOpenAI(
            api_key=settings.HUGGINGFACE_API_KEY,
            base_url=HUGGINGFACE_BASE_URL,
        )
        self._model_name = settings.HUGGINGFACE_MODEL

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
        request = {
            "model": self._model_name,
            "messages": self._build_messages(messages),
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if response_format is not None:
            request["response_format"] = response_format
        response = await self._client.chat.completions.create(**request)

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
        )

        async for chunk in stream:
            delta = chunk.choices[0].delta
            if delta.content:
                yield delta.content
