"""app/llm/base.py: which failures are retryable, and for how long we wait."""
import httpx
from openai import APIConnectionError, APIStatusError, APITimeoutError

from app.llm.base import is_retryable, retry_delay_seconds


class _Headers(dict):
    """Case-shaped stand-in for httpx.Headers — plain dict .get suffices here."""


class _Response:
    def __init__(self, headers: dict):
        self.headers = _Headers(headers)


class _StatusError(Exception):
    def __init__(self, message: str, headers: dict | None = None):
        super().__init__(message)
        if headers is not None:
            self.response = _Response(headers)


def _status_error(status: int) -> APIStatusError:
    request = httpx.Request("POST", "https://provider.test/v1/chat/completions")
    return APIStatusError(
        "provider error",
        response=httpx.Response(status, request=request),
        body=None,
    )


def test_connection_error_is_retryable_despite_carrying_no_status():
    """The SDK is built with max_retries=0, so transport failures reach us
    unretried — nothing below this layer would try again."""
    request = httpx.Request("POST", "https://provider.test/v1/chat/completions")
    assert is_retryable(APIConnectionError(request=request)) is True


def test_timeout_error_is_retryable():
    request = httpx.Request("POST", "https://provider.test/v1/chat/completions")
    assert is_retryable(APITimeoutError(request=request)) is True


def test_rate_limit_and_server_faults_are_retryable():
    assert is_retryable(_status_error(429)) is True
    assert is_retryable(_status_error(503)) is True


def test_client_error_is_not_retryable():
    """A 400 is our own malformed request; repeating it changes nothing."""
    assert is_retryable(_status_error(400)) is False


def test_status_read_from_duck_typed_attribute():
    """Providers differ on where they hang the status; `status` counts too."""
    exc = Exception("upstream unavailable")
    exc.status = 502
    assert is_retryable(exc) is True


def test_error_without_any_status_or_transport_cause_is_not_retryable():
    assert is_retryable(ValueError("bad response shape")) is False


def _delay(exc: Exception, *, max_delay: float = 4.0, skip_above: float = 8.0):
    """Bounds wide enough that the parsing tests below see the raw request."""
    return retry_delay_seconds(
        exc, default=0.2, max_delay=max_delay, skip_above=skip_above
    )


def test_uses_numeric_retry_after_header_when_present():
    exc = _StatusError("rate limited", headers={"Retry-After": "3.5"})
    assert _delay(exc) == 3.5


def test_malformed_header_falls_through_to_message_parsing():
    exc = _StatusError(
        "Rate limit reached. Please try again in 2.1s.",
        headers={"Retry-After": "soon"},
    )
    assert _delay(exc) == 2.1


def test_parses_try_again_in_pattern_case_insensitive_with_space():
    exc = _StatusError("RATE LIMIT: PLEASE TRY AGAIN IN 8.1824999S.")
    assert _delay(exc, max_delay=12.0, skip_above=12.0) == 8.1824999


def test_parses_try_again_in_pattern_without_space_before_s():
    exc = _StatusError("Please try again in 1.005s.")
    assert _delay(exc) == 1.005


def test_no_header_and_no_message_match_uses_default():
    exc = _StatusError("internal server error")
    assert _delay(exc) == 0.2


def test_request_between_the_bounds_is_truncated_to_max_delay():
    """Retrying earlier than asked may draw a second 429, but that lands in the
    same failure path we'd take by not retrying — minus the wait."""
    exc = _StatusError("Please try again in 6s.")
    assert _delay(exc) == 4.0


def test_request_above_the_skip_threshold_yields_no_retry():
    """Truncating 999s to 4s would almost certainly be refused again; the
    caller must fail fast instead of spending its stage budget sleeping."""
    exc = _StatusError("Please try again in 999s.")
    assert _delay(exc) is None


def test_request_exactly_at_the_skip_threshold_still_retries():
    exc = _StatusError("Please try again in 8s.")
    assert _delay(exc) == 4.0


def test_negative_header_value_is_clamped_to_zero():
    exc = _StatusError("rate limited", headers={"Retry-After": "-5"})
    assert _delay(exc) == 0.0
