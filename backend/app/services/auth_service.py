"""Email/password accounts and the opaque session tokens they log in with."""
import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth_session import AuthSession
from app.models.user import User

SESSION_TTL = timedelta(days=30)
MIN_PASSWORD_LENGTH = 8

_hasher = PasswordHasher()


class EmailRegistered(Exception):
    """That email already has an account."""


class InvalidCredentials(Exception):
    """Unknown email or wrong password; the caller never learns which."""


class WeakPassword(Exception):
    """Shorter than MIN_PASSWORD_LENGTH."""


def normalize_email(email: str) -> str:
    return email.strip().lower()


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except VerifyMismatchError:
        return False


def new_token() -> str:
    return secrets.token_urlsafe(32)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def register(db: AsyncSession, email: str, password: str) -> User:
    """Create the account; commit is the caller's."""
    if len(password) < MIN_PASSWORD_LENGTH:
        raise WeakPassword(f"password must be at least {MIN_PASSWORD_LENGTH} characters")
    address = normalize_email(email)
    if await db.scalar(select(User.id).where(User.email == address)):
        raise EmailRegistered(address)
    user = User(email=address, password_hash=hash_password(password))
    db.add(user)
    await db.flush()
    return user


async def login(db: AsyncSession, email: str, password: str) -> str:
    """Open a session and return its raw token, the only time it exists in the
    clear; commit is the caller's."""
    user = await db.scalar(select(User).where(User.email == normalize_email(email)))
    if user is None or not verify_password(password, user.password_hash):
        raise InvalidCredentials("unknown email or wrong password")
    token = new_token()
    db.add(
        AuthSession(
            token_hash=_token_hash(token),
            user_id=user.id,
            expires_at=datetime.now(timezone.utc) + SESSION_TTL,
        )
    )
    await db.flush()
    return token


async def logout(db: AsyncSession, token: str) -> None:
    """Revoke the session the token opened, if it is still open."""
    await db.execute(
        update(AuthSession)
        .where(
            AuthSession.token_hash == _token_hash(token),
            AuthSession.revoked_at.is_(None),
        )
        .values(revoked_at=datetime.now(timezone.utc))
    )


async def resolve(db: AsyncSession, token: str) -> str | None:
    """The user a live token belongs to."""
    return await db.scalar(
        select(AuthSession.user_id).where(
            AuthSession.token_hash == _token_hash(token),
            AuthSession.revoked_at.is_(None),
            AuthSession.expires_at > datetime.now(timezone.utc),
        )
    )
