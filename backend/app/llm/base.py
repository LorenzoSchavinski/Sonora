import json
import logging
import re
from abc import ABC, abstractmethod
from typing import AsyncIterator

from openai import APIConnectionError, APITimeoutError
from pydantic import BaseModel

logger = logging.getLogger(__name__)

_RETRY_AFTER_MESSAGE_RE = re.compile(r"try again in\s*([\d.]+)\s*s", re.IGNORECASE)


class LLMMessage(BaseModel):
    role: str  # "system" | "user" | "assistant"
    content: str


class LLMResponse(BaseModel):
    content: str
    usage: dict | None = None


def extract_json_object(text: str) -> str:
    """Extract first balanced JSON object from text using brace counting."""
    start = text.find("{")
    if start == -1:
        return text
    depth = 0
    in_string = False
    escape = False
    for i in range(start, len(text)):
        c = text[i]
        if escape:
            escape = False
            continue
        if c == "\\":
            escape = True
            continue
        if c == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    return text[start:]


def is_retryable(exc: Exception) -> bool:
    """Whether a failed LLM call is worth one more attempt.

    Two families qualify. Server-side backpressure and faults (429, 5xx),
    read off whichever status attribute the provider's exception exposes.
    And transport failures — a dropped connection or a client-side timeout —
    which carry no status at all: since the SDK is constructed with
    max_retries=0 (openai_compatible.py), nothing below this layer would
    retry them. APITimeoutError subclasses APIConnectionError today; both
    are named so a change in that hierarchy can't silently drop timeouts.
    """
    if isinstance(exc, (APIConnectionError, APITimeoutError)):
        return True

    statuses = [
        getattr(exc, "status_code", None),
        getattr(exc, "status", None),
        getattr(getattr(exc, "response", None), "status_code", None),
    ]
    return any(
        isinstance(status, int) and (status == 429 or status >= 500)
        for status in statuses
    )


def _requested_delay_seconds(exc: Exception, default: float) -> float:
    """The wait the provider asked for, in its own terms — unbounded.

    Priority: a numeric ``Retry-After`` response header, then a "try again
    in Ns" pattern in the provider's error message (observed on Groq 429s),
    then ``default``.
    """
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if headers is not None:
        header_value = headers.get("Retry-After")
        if header_value is not None:
            try:
                return float(header_value)
            except ValueError:
                pass

    match = _RETRY_AFTER_MESSAGE_RE.search(str(exc))
    if match:
        try:
            return float(match.group(1))
        except ValueError:
            pass

    return default


def retry_delay_seconds(
    exc: Exception, *, default: float, max_delay: float, skip_above: float
) -> float | None:
    """How long to wait before retrying a failed LLM call, or None to not retry.

    The sleep is dead time inside a request the user is waiting on, and every
    caller is a stage of a pipeline with a wall budget (spec §14), so the
    provider's requested wait is answered against what the stage can afford:

    * up to ``max_delay``, honoured as asked;
    * between ``max_delay`` and ``skip_above``, truncated to ``max_delay``.
      Retrying sooner than the provider asked risks a second 429, but that
      costs the same failure path we would have taken by not retrying at all,
      minus the wait — so the truncated attempt is worth making;
    * above ``skip_above``, None. Here the gap between the requested wait and
      what we can honour is wide enough that the truncated retry would almost
      certainly be refused again, and the caller is better off entering its
      failure path now with the rest of the wall budget intact.

    Negative values (a stale ``Retry-After``) clamp to 0.
    """
    requested = _requested_delay_seconds(exc, default)
    if requested > skip_above:
        return None
    return max(0.0, min(requested, max_delay))


class LLMProvider(ABC):
    """Abstract interface for LLM providers. Allows swapping Gemini/OpenAI/etc."""

    @abstractmethod
    async def generate(
        self,
        messages: list[LLMMessage],
        temperature: float = 0.7,
        max_tokens: int = 2048,
        *,
        response_format: dict | None = None,
    ) -> LLMResponse:
        """Single-turn completion. Returns full response.

        ``response_format`` controls provider structured output.
        """
        ...

    @abstractmethod
    async def stream(
        self,
        messages: list[LLMMessage],
        temperature: float = 0.7,
        max_tokens: int = 2048,
    ) -> AsyncIterator[str]:
        """Streaming token-by-token for WebSocket chat."""
        ...

    async def generate_json(
        self,
        messages: list[LLMMessage],
        temperature: float = 0.3,
        max_tokens: int = 2048,
    ) -> dict:
        """Generate structured JSON output. Used by planning agent."""
        json_messages = list(messages)
        if json_messages and json_messages[-1].role == "user":
            json_messages[-1] = LLMMessage(
                role="user",
                content=json_messages[-1].content + "\n\nRespond ONLY with valid JSON, no markdown.",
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
