"""The auth routes over ASGI: who gets a token, what a bearer buys, and what
every route answers without one.
"""
from app.services.auth_service import MIN_PASSWORD_LENGTH

EMAIL = "listener@example.com"
PASSWORD = "correct horse battery"


async def _register(client, email: str = EMAIL, password: str = PASSWORD):
    return await client.post(
        "/api/auth/register", json={"email": email, "password": password}
    )


async def _login(client, email: str = EMAIL, password: str = PASSWORD):
    return await client.post(
        "/api/auth/login", json={"email": email, "password": password}
    )


async def test_register_returns_the_new_user_id(client):
    response = await _register(client)

    assert response.status_code == 201
    assert response.json()["user_id"]


async def test_registering_a_taken_email_conflicts(client):
    await _register(client)

    response = await _register(client, password="a different password")

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "email_registered"


async def test_a_too_short_password_is_refused(client):
    response = await _register(client, password="x" * (MIN_PASSWORD_LENGTH - 1))

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "weak_password"


async def test_login_issues_a_token(client):
    await _register(client)

    response = await _login(client)

    assert response.status_code == 200
    assert response.json()["token"]


async def test_login_with_the_wrong_password_is_unauthorized(client):
    await _register(client)

    response = await _login(client, password="not the password")

    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "invalid_credentials"


async def test_me_returns_the_bearers_identity(client):
    user_id = (await _register(client)).json()["user_id"]
    token = (await _login(client)).json()["token"]

    response = await client.get(
        "/api/auth/me", headers={"Authorization": f"Bearer {token}"}
    )

    assert response.status_code == 200
    assert response.json() == {"user_id": user_id, "email": EMAIL}


async def test_me_without_a_bearer_is_unauthenticated(client):
    response = await client.get("/api/auth/me")

    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "unauthenticated"


async def test_logout_revokes_the_token(client, auth_headers):
    logout = await client.post("/api/auth/logout", headers=auth_headers)
    assert logout.status_code == 204

    response = await client.get("/api/auth/me", headers=auth_headers)

    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "unauthenticated"


async def test_a_user_without_a_profile_gets_no_profile(client, auth_headers):
    response = await client.get("/api/profile/me", headers=auth_headers)

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "no_profile"
