"""User data access."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import ScalarSelect, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.modules.identity.models.user import User
from app.modules.identity.rules.email_addresses import normalise_email
from app.shared.database.repository import BaseRepository
from app.shared.exceptions import ConflictError


class UserRepository(BaseRepository[User]):
    """Global user identities.

    Not tenant-scoped: an identity exists before, and independently of, any
    workspace. What a user may do inside a workspace is decided by their
    membership, never by this table.
    """

    model = User

    async def get_by_id(self, user_id: uuid.UUID) -> User | None:
        return await self._first(
            self._select().where(User.id == user_id, User.deleted_at.is_(None))
        )

    async def get_many(self, user_ids: list[uuid.UUID]) -> dict[uuid.UUID, User]:
        """Live users by id, in one statement - what a roster reads (DB-014)."""
        if not user_ids:
            return {}
        rows = await self._all(
            self._select().where(User.id.in_(user_ids), User.deleted_at.is_(None))
        )
        return {row.id: row for row in rows}

    async def get_by_email(self, email: str) -> User | None:
        return await self._first(
            self._select().where(
                User.email == normalise_email(email),
                User.deleted_at.is_(None),
            )
        )

    async def get_by_id_including_deleted(self, user_id: uuid.UUID) -> User | None:
        """Explicit lifecycle/administrative lookup that includes tombstones."""
        return await self._first(self._select().where(User.id == user_id))

    async def get_by_email_including_deleted(self, email: str) -> User | None:
        """Explicit uniqueness lookup; deleted identities retain their email."""
        return await self._first(self._select().where(User.email == normalise_email(email)))

    async def bump_token_version(self, user_id: uuid.UUID) -> int | None:
        """Raise `token_version` in the database, atomically, and return it.

        `user.token_version += 1` reads a value into Python and writes it back,
        which loses an increment when two requests do it at once. That is
        tolerable where a person presses a button twice; it is not tolerable on
        the refresh-reuse path (ADR-039), where simultaneous replays are the
        expected shape of an attack and the whole response is a single
        increment. Doing it as one `UPDATE ... RETURNING` makes concurrent
        teardowns compose instead of cancelling out.

        `synchronize_session=False` because the row is refreshed below rather
        than patched in the identity map, and returns None when no such user
        exists, so a caller can tell "nothing to revoke" from "revoked".
        """
        statement = (
            update(User)
            .where(User.id == user_id)
            .values(token_version=User.token_version + 1)
            .returning(User.token_version)
        )
        result = await self._session.execute(
            statement,
            execution_options={"synchronize_session": False},
        )
        version = result.scalar_one_or_none()
        return int(version) if version is not None else None

    async def create(
        self,
        *,
        email: str,
        full_name: str | None = None,
        hashed_password: str | None = None,
        avatar_url: str | None = None,
    ) -> User:
        """Create an identity.

        The password hash is optional: an invited user has an account before
        they choose a password. Hashing itself belongs to Phase 2, and a plain
        password must never reach this method.
        """
        normalised = normalise_email(email)
        # A deleted identity remains a tombstone. Reusing its address would
        # silently attach a new person to historical memberships, identities,
        # messages and audit records protected by database foreign keys.
        if await self.get_by_email_including_deleted(normalised) is not None:
            raise ConflictError("An account with that email address already exists.")
        return self.add(
            User(
                email=normalised,
                full_name=full_name.strip() if full_name else None,
                hashed_password=hashed_password,
                avatar_url=avatar_url,
                is_active=True,
            )
        )

    async def tombstone(self, user_id: uuid.UUID, *, at: datetime) -> User | None:
        """End an account for good, in one statement; None if it already ended.

        One statement, so a deletion cannot leave an active account or keep
        credentials minted before it.
        """
        statement = (
            update(User)
            .where(User.id == user_id, User.deleted_at.is_(None))
            .values(
                deleted_at=at,
                is_active=False,
                token_version=User.token_version + 1,
                # A tombstone holds no authority, so it should not be recorded
                # as holding a role (§7 of the remediation brief). The history
                # is not lost - the role it held goes into the audit entry the
                # closure writes, which is where a question about who used to
                # have authority belongs. Every query here filters on lifecycle
                # anyway, so this is the second lock on the same door: it makes
                # the *data* true rather than only the readers careful, and it
                # keeps tombstones written before this change readable.
                platform_role=None,
            )
            .returning(User)
        )
        result = await self.session.execute(
            statement, execution_options={"synchronize_session": False}
        )
        return result.scalar_one_or_none()


def full_name_of(user_id: InstrumentedAttribute[uuid.UUID | None]) -> ScalarSelect[str | None]:
    """The name of the person a column names, for the query that has the column."""
    return select(User.full_name).where(User.id == user_id).scalar_subquery()


async def locale_of(session: AsyncSession, user_id: uuid.UUID) -> str | None:
    """The language this person chose, as this session holds it."""
    user = await session.get(User, user_id)
    return user.locale if user is not None else None
