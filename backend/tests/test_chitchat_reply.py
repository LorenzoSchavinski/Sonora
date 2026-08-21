"""Chitchat reply path (spec §3.2, §14): the route helper answers through the
responder's call machinery, so a single 429 costs a retry — not the fixed
greeting. Only an exhausted chain (primary retry + configured fallback)
degrades."""
import asyncio

import pytest

from app.api.recommendations import CHITCHAT_FALLBACK_EN, _chitchat_text
from app.config import get_settings
from app.llm.base import LLMResponse
from app.services import responder
from app.services.memory_service import MemoryService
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


async def _reply(db, message: str = "oi", record: RequestRecord | None = None) -> str:
    return await _chitchat_text(
        message, MemoryService(db), SESSION, record or RequestRecord()
    )


async def test_plain_text_reply_uses_the_chitchat_params_and_no_schema(primary_llm, db):
    fake = primary_llm(["  Oi! Como posso ajudar?  "])

    assert await _reply(db) == "Oi! Como posso ajudar?"

    call = fake.calls[0]
    assert (call["temperature"], call["max_tokens"]) == (0.7, 256)
    assert call["response_format"] is None


async def test_retries_once_on_429_with_the_delay_the_provider_asked_for(
    primary_llm, fallback_llm, monkeypatch, db
):
    """The blocker: before this path went through the responder, this 429 was
    the whole turn — the listener got the greeting instead of a reply."""
    error = _StatusError(429)
    error.args = ("Rate limit reached. Please try again in 2.5s.",)
    sleeps: list[float] = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    fake = primary_llm([error, "Oi! Como posso ajudar?"])
    fallback_llm(None)

    assert await _reply(db) == "Oi! Como posso ajudar?"
    assert len(fake.calls) == 2
    assert sleeps == [2.5]


async def test_configured_fallback_answers_after_the_primary_exhausts_its_retry(
    primary_llm, fallback_llm, db
):
    primary = primary_llm([_StatusError(429), _StatusError(503)])
    fallback = fallback_llm(["Oi! Vamos de música?"])

    assert await _reply(db) == "Oi! Vamos de música?"
    assert len(primary.calls) == 2
    call = fallback.calls[0]
    assert (call["temperature"], call["max_tokens"]) == (0.7, 256)
    assert call["response_format"] is None


async def test_greeting_only_after_retry_and_fallback_both_fail(
    primary_llm, fallback_llm, db
):
    primary = primary_llm([_StatusError(429), _StatusError(503)])
    fallback = fallback_llm([_StatusError(503)])

    assert await _reply(db) == CHITCHAT_FALLBACK_EN
    assert len(primary.calls) == 2
    assert len(fallback.calls) == 1


async def test_greeting_when_nothing_is_configured_to_fall_back_to(
    primary_llm, fallback_llm, db
):
    primary = primary_llm([_StatusError(429), _StatusError(503)])
    fallback_llm(None)

    assert await _reply(db) == CHITCHAT_FALLBACK_EN
    assert len(primary.calls) == 2


async def test_non_retryable_error_degrades_after_a_single_call(
    primary_llm, fallback_llm, db
):
    """A refusal answers the same everywhere: no retry, no fallback."""
    primary = primary_llm([_StatusError(400)])
    fallback = fallback_llm(["never used"])

    assert await _reply(db) == CHITCHAT_FALLBACK_EN
    assert len(primary.calls) == 1
    assert fallback.calls == []


async def test_a_backoff_past_the_stage_bound_skips_straight_to_the_fallback(
    primary_llm, fallback_llm, monkeypatch, db
):
    requested = get_settings().RESPONDER_RETRY_SKIP_ABOVE_SECONDS + 1
    error = _StatusError(429)
    error.args = (f"Rate limit reached. Please try again in {requested}s.",)
    sleeps: list[float] = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    primary = primary_llm([error])
    fallback = fallback_llm(["Oi! Vamos de música?"])

    assert await _reply(db) == "Oi! Vamos de música?"
    assert len(primary.calls) == 1
    assert len(fallback.calls) == 1
    assert sleeps == []


async def test_an_empty_completion_is_retried_then_degrades(primary_llm, fallback_llm, db):
    """No schema holds this mode, so a blank answer is the unusable-output case:
    the same one retry the recommend modes get, then the greeting."""
    primary = primary_llm(["   ", ""])
    fallback = fallback_llm(["never used"])

    assert await _reply(db) == CHITCHAT_FALLBACK_EN
    assert len(primary.calls) == 2
    assert fallback.calls == []
