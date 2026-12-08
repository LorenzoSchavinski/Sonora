import json
import logging
import re
from abc import ABC, abstractmethod
from typing import AsyncIterator

from openai import APIConnectionError, APITimeoutError
from pydantic import BaseModel

logger = logging.getLogger(__name__)

_RETRY_AFTER_MESSAGE_RE = re.compile(r"try again in\s*([\d.]+)\s*s", re.IGNORECASE)

# A provider asking for longer than this gets no retry: sleeping that long
# inside a user request is worse than degrading to the fallback.
RETRY_WAIT_CAP_SECONDS = 5.0


class LLMMessage(BaseModel):
    role: str  # "system" | "user" | "assistant"
    content: str


class LLMResponse(BaseModel):
    content: str
    usage: dict | None = None


def strip_code_fence(text: str) -> str:
    """The payload inside a markdown code fence, or the text unchanged. Markers are
    cut positionally, since a degenerate fence has no interior lines to keep."""
    if not text.startswith("```"):
        return text
    body = text[3:]
    closing = body.rfind("```")
    if closing != -1:
        body = body[:closing]
    first_newline = body.find("\n")
    if first_newline != -1:
        body = body[first_newline + 1:]
    return body.strip()


def _balanced_object_end(text: str, start: int) -> int | None:
    """Index of the brace closing the object opened at ``start``, or None when it
    never closes. Brace counting skips string literals."""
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
                return i
    return None


def extract_json_object(text: str) -> str:
    """The first balanced JSON object that parses, or the text from its first brace.
    Successive braces are tried: a prose prefix can carry a literal ``{artist}``."""
    first = text.find("{")
    if first == -1:
        return text
    start = first
    while start != -1:
        end = _balanced_object_end(text, start)
        if end is not None:
            candidate = text[start:end + 1]
            try:
                json.loads(candidate)
            except json.JSONDecodeError:
                pass
            else:
                return candidate
        start = text.find("{", start + 1)
    return text[first:]


def is_retryable(exc: Exception) -> bool:
    """Whether a failed LLM call is worth one more attempt: server-side faults (429,
    5xx) and transport failures. SDK clients use max_retries=0, so nothing else does."""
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
    """The wait the provider asked for, unbounded: a numeric ``Retry-After`` header,
    then a "try again in Ns" pattern in the error message, then ``default``."""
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


def retry_delay_seconds(exc: Exception, *, default: float) -> float | None:
    """What the provider asked for, ``default`` when it named none, or None past
    ``RETRY_WAIT_CAP_SECONDS`` so the caller falls back instead of sleeping."""
    wait = max(0.0, _requested_delay_seconds(exc, default))
    if wait > RETRY_WAIT_CAP_SECONDS:
        return None
    return wait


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
        """Single-turn completion, full response. ``response_format`` controls
        provider structured output."""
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
        *,
        response_format: dict | None = None,
    ) -> dict:
        """Generate structured JSON output. Used by the profile role."""
        json_messages = list(messages)
        if json_messages and json_messages[-1].role == "user":
            json_messages[-1] = LLMMessage(
                role="user",
                content=json_messages[-1].content + "\n\nRespond ONLY with valid JSON, no markdown.",
            )

        response = await self.generate(
            json_messages,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
        )

        text = response.content.strip()
        logger.debug(f"Raw LLM response: {text[:500]}")

        text = strip_code_fence(text)

        if not text.startswith("{"):
            text = extract_json_object(text)

        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            logger.error(f"JSON parse failed: {e}. Raw text: {text[:300]}")
            raise
