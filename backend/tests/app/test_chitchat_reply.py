"""Chitchat reply path: the route helper answers through the responder's call
machinery, so a single 429 costs a retry rather than the fixed greeting. Only
an exhausted chain of primary retry plus fallback degrades.

The retry/backoff/fallback chain itself is `responder._call`'s contract and is
covered row by row in `tests/pipeline/delivery/test_responder.py` and
`tests/llm/test_llm_base.py`. This file only owns the call shape
(`_chitchat_text` -> `respond_chitchat`) and the one degrade path unique to
chitchat: `ResponderFailure` -> the fixed greeting in the profile's language.
"""
import pytest

from app.api.recommendations import _chitchat_text
from app.llm.base import LLMResponse
from app.services import responder
from app.services.memory_service import MemoryService
from app.services.reply_text import text
from app.services.request_telemetry import RequestRecord

SESSION = "sess-chitchat"


class _StatusError(Exception):
    def __init__(self, status_code: int):
        super().__init__(f"status {status_code}")
        self.status_code = status_code


class _FakeLLM:
    """Scripted provider: each outcome is an exception to raise or a content
    string to return; every call's kwargs are captured for assertions."""

    def __init__(self, outcomes: list):
        self._outcomes = list(outcomes)
        self.calls: list[dict] = []

    async def generate(self, messages, temperature, max_tokens, *, response_format=None):
        self.calls.append({
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "response_format": response_format,
        })
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return LLMResponse(content=outcome)


@pytest.fixture
def primary_llm(monkeypatch):
    def install(outcomes: list) -> _FakeLLM:
        fake = _FakeLLM(outcomes)
        monkeypatch.setattr(responder, "get_llm_for_role", lambda role: fake)
        monkeypatch.setattr(responder, "_RETRY_BACKOFF_SECONDS", 0)
        return fake
    return install


@pytest.fixture
def fallback_llm(monkeypatch):
    """Install a scripted fallback provider, or None for "none configured"."""
    def install(outcomes: list | None) -> _FakeLLM | None:
        fake = _FakeLLM(outcomes) if outcomes is not None else None
        monkeypatch.setattr(responder, "get_fallback_llm_for_role", lambda role: fake)
        return fake
    return install


async def _reply(
    db, message: str = "oi", record: RequestRecord | None = None, language: str = "en"
) -> str:
    return await _chitchat_text(
        message, MemoryService(db), SESSION, 1, record or RequestRecord(), language,
        verdicts=[], unmatched=0, profile_summary="",
    )


async def test_plain_text_reply_uses_the_chitchat_params_and_no_schema(primary_llm, db):
    fake = primary_llm(["  Oi! Como posso ajudar?  "])

    assert await _reply(db, language="pt-BR") == "Oi! Como posso ajudar?"

    call = fake.calls[0]
    assert (call["temperature"], call["max_tokens"]) == (0.7, 1024)
    assert call["response_format"] is None
    assert "Write the message in Brazilian Portuguese" in call["messages"][0].content


@pytest.mark.parametrize("language", ["en", "pt-BR"])
async def test_greeting_only_after_retry_and_fallback_both_fail(
    primary_llm, fallback_llm, db, language
):
    primary = primary_llm([_StatusError(429), _StatusError(503)])
    fallback = fallback_llm([_StatusError(503)])

    assert await _reply(db, language=language) == text("chitchat_fallback", language)
    assert len(primary.calls) == 2
    assert len(fallback.calls) == 1
