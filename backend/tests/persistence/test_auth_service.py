"""Account registration and the session tokens login hands out."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.models.auth_session import AuthSession
from app.services.auth_service import (
    EmailRegistered,
    InvalidCredentials,
    WeakPassword,
    login,
    logout,
    register,
    resolve,
    verify_password,
)

EMAIL = "  Owner@Example.com "
PASSWORD = "correct horse"


async def test_register_normalizes_the_email_and_stores_only_a_hash(db):
    user = await register(db, EMAIL, PASSWORD)

    assert user.email == "owner@example.com"
    assert user.password_hash.startswith("$argon2")
    assert verify_password(PASSWORD, user.password_hash)


async def test_a_second_account_on_the_same_email_is_refused(db):
    await register(db, EMAIL, PASSWORD)

    with pytest.raises(EmailRegistered):
        await register(db, "owner@example.com", "another password")


async def test_a_short_password_is_refused(db):
    with pytest.raises(WeakPassword):
        await register(db, EMAIL, "short")


async def test_login_returns_a_token_that_resolves_to_its_user(db):
    user = await register(db, EMAIL, PASSWORD)

    token = await login(db, EMAIL, PASSWORD)

    assert await resolve(db, token) == user.id


@pytest.mark.parametrize(
    "email, password",
    [(EMAIL, "wrong password"), ("stranger@example.com", PASSWORD)],
)
async def test_bad_credentials_fail_the_same_way(db, email, password):
    """A wrong password and an unknown email are indistinguishable to the caller."""
    await register(db, EMAIL, PASSWORD)

    with pytest.raises(InvalidCredentials):
        await login(db, email, password)


async def test_logging_out_an_unknown_token_is_not_an_error(db):
    await logout(db, "never issued")


async def test_an_expired_token_resolves_to_nothing(db):
    await register(db, EMAIL, PASSWORD)
    token = await login(db, EMAIL, PASSWORD)

    session = await db.scalar(select(AuthSession))
    session.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    await db.flush()

    assert await resolve(db, token) is None
