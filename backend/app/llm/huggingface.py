import json
import logging
from typing import AsyncIterator

from openai import AsyncOpenAI

from app.config import get_settings
from app.llm.base import LLMMessage, LLMProvider, LLMResponse, extract_json_object
from app.llm.usage_tracker import record as _record_usage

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
    ) -> LLMResponse:
        logger.info("llm_call provider=%s model=%s", self.__class__.__name__, self._model_name)
        response = await self._client.chat.completions.create(
            model=self._model_name,
            messages=self._build_messages(messages),
            temperature=temperature,
            max_tokens=max_tokens,
        )

        content = response.choices[0].message.content or ""
        usage = None
        if response.usage:
            usage = {
                "prompt_tokens": response.usage.prompt_tokens,
                "completion_tokens": response.usage.completion_tokens,
            }

        # Some Inference Provider backends omit usage; record zeros so the call
        # still shows up in the tracker without crashing.
        _record_usage(usage or {"prompt_tokens": 0, "completion_tokens": 0}, self._model_name)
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

    async def generate_json(
        self,
        messages: list[LLMMessage],
        temperature: float = 0.3,
        max_tokens: int = 2048,
    ) -> dict:
        json_messages = list(messages)
        if json_messages and json_messages[-1].role == "user":
            json_messages[-1] = LLMMessage(
                role="user",
                content=json_messages[-1].content + "\n\nResponda APENAS com JSON valido, sem markdown.",
            )

        response = await self.generate(json_messages, temperature=temperature, max_tokens=max_tokens)

        text = response.content.strip()
        logger.debug(f"Raw LLM response: {text[:500]}")

        if text.startswith("```"):
            lines = text.split("\n")
            text = "\n".join(lines[1:-1]) if len(lines) > 2 else text
            text = text.strip()

        if not text.startswith("{"):
            text = extract_json_object(text)

        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            logger.error(f"JSON parse failed: {e}. Raw text: {text[:300]}")
            raise
