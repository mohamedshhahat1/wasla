"""What other modules may read and record of this one's tables, a function for each need.

The repositories stay private: what is not here, nobody else can do.
"""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.identity.models.user import User
from app.modules.identity.repositories.user_repository import UserRepository


async def find_user_by_email(session: AsyncSession, email: str) -> User | None:
    """The live account with this address, if there is one."""
    return await UserRepository(session).get_by_email(email)


async def users_by_id(session: AsyncSession, user_ids: list[uuid.UUID]) -> dict[uuid.UUID, User]:
    """Live users by id, in one statement - what a roster reads (DB-014)."""
    return await UserRepository(session).get_many(user_ids)


async def find_user_by_email_including_deleted(session: AsyncSession, email: str) -> User | None:
    """Explicit uniqueness lookup; deleted identities retain their email."""
    return await UserRepository(session).get_by_email_including_deleted(email)


async def create_user(
    session: AsyncSession,
    *,
    email: str,
    full_name: str | None = None,
    hashed_password: str | None = None,
    avatar_url: str | None = None,
) -> User:
    """Create an identity."""
    return await UserRepository(session).create(
        email=email, full_name=full_name, hashed_password=hashed_password, avatar_url=avatar_url
    )


async def find_user(session: AsyncSession, user_id: uuid.UUID) -> User | None:
    """The live account, if there is one."""
    return await UserRepository(session).get_by_id(user_id)


__all__ = [
    "create_user",
    "find_user",
    "find_user_by_email",
    "find_user_by_email_including_deleted",
    "users_by_id",
]
