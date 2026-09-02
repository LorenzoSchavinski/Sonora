"""The session cookie's name has one source: Settings.SESSION_COOKIE_NAME.

The middleware reads it for both the incoming lookup and the Set-Cookie
response, so a hardcoded literal anywhere fails the non-default name here.
"""
from starlette.requests import Request
from starlette.responses import Response

import app.main as main
from app.config import Settings


def _request(cookie_header: str = "") -> Request:
    headers = [(b"cookie", cookie_header.encode())] if cookie_header else []
    return Request({"type": "http", "method": "GET", "path": "/", "headers": headers})


async def _passthrough(request: Request) -> Response:
    return Response()


async def test_session_cookie_name_comes_from_settings(monkeypatch):
    monkeypatch.setattr(
        main, "get_settings", lambda: Settings(SESSION_COOKIE_NAME="custom_sid")
    )

    carried = _request("custom_sid=known-id")
    await main.session_middleware(carried, _passthrough)
    assert carried.state.session_id == "known-id"

    fresh = _request()
    response = await main.session_middleware(fresh, _passthrough)
    assert fresh.state.session_id != "known-id"
    assert response.headers["set-cookie"].startswith("custom_sid=")
