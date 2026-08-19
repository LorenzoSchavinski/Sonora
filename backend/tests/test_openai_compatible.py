"""app/llm/openai_compatible.py: how the shared SDK client is constructed.

These settings are invisible at the call sites but decide the real failure
behaviour of every provider built on this class, so they get pinned here.
"""
from app.config import get_settings
from app.llm import openai_compatible
from app.llm.openai_compatible import OpenAICompatibleProvider


class _RecordingClient:
    """Stands in for AsyncOpenAI, capturing the constructor kwargs."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs


def _build(monkeypatch) -> _RecordingClient:
    monkeypatch.setattr(openai_compatible, "AsyncOpenAI", _RecordingClient)
    provider = OpenAICompatibleProvider(
        base_url="https://provider.test/v1",
        api_key="test-key",
        model="test-model",
    )
    return provider._client


def test_sdk_retries_are_disabled(monkeypatch):
    """The SDK's own retries would stack underneath proposer/responder's
    single explicit retry, turning one visible retry into up to six calls."""
    assert _build(monkeypatch).kwargs["max_retries"] == 0


def test_timeout_is_explicit_and_configured(monkeypatch):
    """Without this the SDK default (~600s) applies and a hung provider
    parks the whole chat turn."""
    assert _build(monkeypatch).kwargs["timeout"] == get_settings().LLM_TIMEOUT_SECONDS
