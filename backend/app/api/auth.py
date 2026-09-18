import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.identity import get_user_id
from app.database import get_db
from app.models.user import User
from app.services import auth_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["auth"])

_DATABASE_UNAVAILABLE = "Service temporarily unavailable. Try again in a moment."


class Credentials(BaseModel):
    email: str
    password: str


def _database_failure(exc: SQLAlchemyError) -> HTTPException:
    logger.warning("auth database unavailable: %s", type(exc).__name__)
    return HTTPException(status_code=503, detail=_DATABASE_UNAVAILABLE)


@router.post("/register", status_code=201)
async def register(payload: Credentials, db: AsyncSession = Depends(get_db)) -> dict:
    try:
        user = await auth_service.register(db, payload.email, payload.password)
        await db.commit()
    except auth_service.EmailRegistered as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "email_registered", "message": "That email is already registered."},
        ) from exc
    except auth_service.WeakPassword as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "weak_password",
                "message": f"Password must be at least {auth_service.MIN_PASSWORD_LENGTH} characters.",
            },
        ) from exc
    except SQLAlchemyError as exc:
        raise _database_failure(exc) from exc
    return {"user_id": user.id}


@router.post("/login")
async def login(payload: Credentials, db: AsyncSession = Depends(get_db)) -> dict:
    try:
        token = await auth_service.login(db, payload.email, payload.password)
        await db.commit()
    except auth_service.InvalidCredentials as exc:
        raise HTTPException(
            status_code=401,
            detail={"code": "invalid_credentials", "message": "Wrong email or password."},
        ) from exc
    except SQLAlchemyError as exc:
        raise _database_failure(exc) from exc
    return {"token": token}


@router.post("/logout", status_code=204, dependencies=[Depends(get_user_id)])
async def logout(request: Request, db: AsyncSession = Depends(get_db)) -> None:
    """Revokes the token that authenticated this call, not the user's other sessions."""
    try:
        await auth_service.logout(db, request.state.token)
        await db.commit()
    except SQLAlchemyError as exc:
        raise _database_failure(exc) from exc


@router.get("/me")
async def me(
    user_id: str = Depends(get_user_id), db: AsyncSession = Depends(get_db)
) -> dict:
    try:
        user = await db.get(User, user_id)
    except SQLAlchemyError as exc:
        raise _database_failure(exc) from exc
    return {"user_id": user.id, "email": user.email}
