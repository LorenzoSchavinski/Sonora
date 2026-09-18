"""ASGI-level fixtures: the real app driven in-process against the test database."""
import httpx
import pytest

from app import main
from app.database import get_db

FIXTURE_EMAIL = "fixture@example.com"
FIXTURE_PASSWORD = "fixture-password"


@pytest.fixture
async def client(db, session_factory, monkeypatch):
    """The app with no caller identity: routes take the test session, and the
    auth middleware resolves bearer tokens against the same tmp database."""
    monkeypatch.setattr(main, "SessionLocal", session_factory)
    main.app.dependency_overrides[get_db] = lambda: db
    try:
        # No lifespan: it gates on schema readiness, LLM roles and the outbox worker.
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            yield http
    finally:
        main.app.dependency_overrides.pop(get_db, None)


@pytest.fixture
async def auth_headers(client):
    """Bearer header of one registered, logged-in user."""
    credentials = {"email": FIXTURE_EMAIL, "password": FIXTURE_PASSWORD}
    await client.post("/api/auth/register", json=credentials)
    response = await client.post("/api/auth/login", json=credentials)
    return {"Authorization": f"Bearer {response.json()['token']}"}
