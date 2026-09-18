"""Caller identity for every route: the authenticated user and the profile it owns."""
from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models.profile import UserProfile


def get_user_id(request: Request) -> str:
    user_id = request.state.user_id
    if user_id is None:
        raise HTTPException(
            status_code=401,
            detail={"code": "unauthenticated", "message": "Sign in to continue."},
        )
    return user_id


async def find_profile_id(user_id: str, db: AsyncSession) -> int | None:
    result = await db.execute(
        select(UserProfile.id).where(UserProfile.user_id == user_id)
    )
    return result.scalar_one_or_none()


async def get_profile_id(
    user_id: str = Depends(get_user_id),
    db: AsyncSession = Depends(get_db),
) -> int:
    profile_id = await find_profile_id(user_id, db)
    if profile_id is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "no_profile", "message": "No profile for this user yet."},
        )
    return profile_id
