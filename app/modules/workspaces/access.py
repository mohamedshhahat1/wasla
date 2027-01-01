"""What other modules may read and record of this one's tables, a function for each need.

The repositories stay private: what is not here, nobody else can do.
"""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.workspaces.models.membership import Membership
from app.modules.workspaces.models.tenant import Tenant
from app.modules.workspaces.repositories.membership_repository import (
    MembershipRepository,
    UserMembershipRepository,
)
from app.modules.workspaces.repositories.tenant_repository import TenantRepository


async def hold_active_membership(
    session: AsyncSession, user_id: uuid.UUID, *, tenant_id: uuid.UUID
) -> Membership:
    """This user's active membership, share-locked until the transaction ends, or a 404."""
    return await MembershipRepository(session, tenant_id=tenant_id).hold_active_for_user(user_id)


async def find_active_membership(
    session: AsyncSession, user_id: uuid.UUID, *, tenant_id: uuid.UUID
) -> Membership | None:
    """The membership that currently authorises this user here, if any."""
    return await MembershipRepository(session, tenant_id=tenant_id).get_for_user(user_id)


async def active_owners(session: AsyncSession, *, tenant_id: uuid.UUID) -> list[Membership]:
    """Everyone who currently holds ownership of this workspace."""
    return await MembershipRepository(session, tenant_id=tenant_id).list_active_owners()


async def workspace_members(
    session: AsyncSession, *, tenant_id: uuid.UUID, include_revoked: bool = False
) -> list[Membership]:
    """The workspace's roster, oldest first."""
    return await MembershipRepository(session, tenant_id=tenant_id).list_members(
        include_revoked=include_revoked
    )


async def find_workspace(session: AsyncSession, tenant_id: uuid.UUID) -> Tenant | None:
    """The workspace, if there is one. A deleted one is still found, with `deleted_at` set."""
    return await TenantRepository(session).get_by_id(tenant_id)


async def lock_workspace(session: AsyncSession, tenant_id: uuid.UUID) -> Tenant | None:
    """The workspace row, held under ``FOR UPDATE`` until this transaction ends."""
    return await TenantRepository(session).lock(tenant_id)


async def owned_live_workspaces(
    session: AsyncSession, user_id: uuid.UUID
) -> list[tuple[Membership, Tenant]]:
    """Workspaces this person owns that are still alive, with the tenant row."""
    return await UserMembershipRepository(session).list_owned_live_workspaces(user_id)


async def all_memberships_of(session: AsyncSession, user_id: uuid.UUID) -> list[Membership]:
    """Every membership this person holds, revoked ones included."""
    return await UserMembershipRepository(session).list_all_for_user(user_id)


__all__ = [
    "active_owners",
    "all_memberships_of",
    "find_active_membership",
    "find_workspace",
    "hold_active_membership",
    "lock_workspace",
    "owned_live_workspaces",
    "workspace_members",
]
