"""app/llm/base.py: which failures are retryable, whether a Retry-After wait is
honored, and how JSON is recovered from fenced or prose-wrapped model output."""
import json

import httpx
import pytest
from openai import APIStatusError

from app.llm.base import extract_json_object, is_retryable, retry_delay_seconds, strip_code_fence


def _status_error(status: int, headers: dict | None = None) -> APIStatusError:
    request = httpx.Request("POST", "https://provider.test/v1/chat/completions")
    return APIStatusError(
        "provider error",
        response=httpx.Response(status, request=request, headers=headers or {}),
        body=None,
    )


@pytest.mark.parametrize(
    "exc,expected_delay",
    [
        pytest.param(
            _status_error(429, headers={"Retry-After": "3.5"}), 3.5,
            id="rate_limit_honors_retry_after_header",
        ),
        pytest.param(
            _status_error(503), 0.2,
            id="server_fault_falls_back_to_default_wait",
        ),
        pytest.param(
            _status_error(400), None,
            id="client_error_is_not_retried",
        ),
    ],
)
def test_retry_on_429_503_honors_retry_after(exc, expected_delay):
    """429/503 are retried, honoring a numeric Retry-After header when present and
    falling back to the caller's default wait when absent; a 400 is our own
    malformed request and is never retried at all — the SDK is built with
    max_retries=0, so this layer is the only one that decides."""
    if expected_delay is None:
        assert is_retryable(exc) is False
    else:
        assert is_retryable(exc) is True
        assert retry_delay_seconds(exc, default=0.2) == expected_delay


def test_json_fence_and_prose_wrapped_extraction():
    """A single-line code fence strips cleanly even though no interior line
    exists to keep, and a prose reply carrying a literal ``{artist}`` placeholder
    before the real payload still yields only the payload's balanced brace pair."""
    payload = '{"action": "recommend"}'
    assert json.loads(strip_code_fence(f"```{payload}```")) == {"action": "recommend"}

    text = 'Sure — based on {artist}: {"action": "recommend", "flags": {}}'
    assert extract_json_object(text) == '{"action": "recommend", "flags": {}}'
