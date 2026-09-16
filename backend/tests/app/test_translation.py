"""DeepL line translation: one request carries every line, and each way the
call can fail answers None instead of raising.
"""
import logging
from types import SimpleNamespace

import httpx
import pytest

from app.services import translation


class _Client:
    """httpx stand-in serving one scripted response or error, recording the request."""

    def __init__(self, outcome: httpx.Response | Exception):
        self._outcome = outcome
        self.calls: list[dict] = []

    async def post(self, url, *, data, headers):
        self.calls.append({"url": url, "data": data, "headers": headers})
        if isinstance(self._outcome, Exception):
            raise self._outcome
        return self._outcome


def _response(status: int, payload: dict) -> httpx.Response:
    return httpx.Response(
        status, json=payload, request=httpx.Request("POST", translation.API_URL)
    )


def _install(monkeypatch, outcome, key: str = "key") -> _Client:
    client = _Client(outcome)
    monkeypatch.setattr(
        translation, "get_settings", lambda: SimpleNamespace(DEEPL_API_KEY=key)
    )
    monkeypatch.setattr(translation, "_client", client)
    return client


async def test_lines_go_out_as_one_request_and_come_back_in_order(monkeypatch):
    client = _install(monkeypatch, _response(200, {"translations": [
        {"detected_source_language": "EN", "text": "rock"},
        {"detected_source_language": "EN", "text": "sem pagode"},
    ]}))

    translated = await translation.translate_lines(["rock", "no pagode"], "pt-BR")

    assert translated == ["rock", "sem pagode"]
    assert client.calls == [{
        "url": translation.API_URL,
        "data": {"text": ["rock", "no pagode"], "target_lang": "PT-BR"},
        "headers": {"Authorization": "DeepL-Auth-Key key"},
    }]


async def test_english_is_asked_for_as_a_regional_target(monkeypatch):
    """DeepL retires bare EN as a target; the profile's "en" maps to EN-US."""
    client = _install(monkeypatch, _response(200, {"translations": [{"text": "rock"}]}))

    await translation.translate_lines(["rock em português"], "en")

    assert client.calls[0]["data"]["target_lang"] == "EN-US"


async def test_a_missing_key_answers_none_without_a_request(monkeypatch, caplog):
    client = _install(monkeypatch, _response(200, {"translations": []}), key=" ")

    with caplog.at_level(logging.WARNING, logger="app.services.translation"):
        assert await translation.translate_lines(["rock"], "pt-BR") is None

    assert client.calls == []
    assert "no api key" in caplog.text


@pytest.mark.parametrize(
    "outcome",
    [
        pytest.param(_response(403, {"message": "bad key"}), id="non_200"),
        pytest.param(
            httpx.ConnectError("down", request=httpx.Request("POST", translation.API_URL)),
            id="transport",
        ),
        pytest.param(_response(200, {"translations": [{"text": "rock"}]}), id="count_mismatch"),
    ],
)
async def test_every_failure_answers_none_and_logs(monkeypatch, caplog, outcome):
    _install(monkeypatch, outcome)

    with caplog.at_level(logging.WARNING, logger="app.services.translation"):
        assert await translation.translate_lines(["rock", "no pagode"], "pt-BR") is None

    assert "DeepL" in caplog.text
