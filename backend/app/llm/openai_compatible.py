import logging
from typing import AsyncIterator

from openai import AsyncOpenAI

from app.config import get_settings
from app.llm.base import LLMMessage, LLMProvider, LLMResponse

logger = logging.getLogger(__name__)


class OpenAICompatibleProvider(LLMProvider):
    """Chat-completions provider for vendors exposing an OpenAI-compatible API.

    Concrete providers subclass this and supply their base URL, key and model.
    """

    def __init__(self, *, base_url: str, api_key: str, model: str):
        if not api_key:
            raise ValueError(f"{type(self).__name__} requires a non-empty api_key")
        # max_retries=0: the SDK's own default retry (up to 2, honoring the
        # server's Retry-After) is invisible to callers and stacks silently
        # underneath proposer.py/responder.py's own explicit 429/5xx retry —
        # up to 6 real attempts for what looks like "1 retry" from here.
        # Disabling it makes our own retry logic the only layer, so a 429
        # surfaces immediately instead of after the SDK already spent one
        # or more hidden backoff waits on our behalf.
        # timeout: explicit, because the SDK default (~600s) would let one
        # hung provider hold a chat turn open long past any useful deadline.
        # A breach raises APITimeoutError, which base.is_retryable classifies
        # as retryable.
        self._client = AsyncOpenAI(
            api_key=api_key,
            base_url=base_url,
            max_retries=0,
            timeout=get_settings().LLM_TIMEOUT_SECONDS,
        )
        self._model_name = model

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
        if logger.isEnabledFor(logging.DEBUG):
            prompt_text = "\n".join(f"--- {m.role} ---\n{m.content}" for m in messages)
            logger.debug("llm_prompt provider=%s model=%s\n%s", self.__class__.__name__, self._model_name, prompt_text)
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
        logger.debug("llm_response provider=%s model=%s\n%s", self.__class__.__name__, self._model_name, content)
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
