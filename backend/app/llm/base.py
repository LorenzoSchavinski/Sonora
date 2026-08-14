import json
import logging
from abc import ABC, abstractmethod
from typing import AsyncIterator

from pydantic import BaseModel

logger = logging.getLogger(__name__)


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
