"""Which workspaces a person belongs to: the answer to identity's port."""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.workspaces.models.membership import Membership
from app.modules.workspaces.models.tenant import Tenant
from app.modules.workspaces.repositories.membership_repository import UserMembershipRepository
from app.modules.workspaces.repositories.tenant_repository import TenantRepository


class MembershipDirectory:
    """`identity.ports.WorkspaceDirectory`, over the caller's session."""

    def __init__(self, session: AsyncSession) -> None:
        self._memberships = UserMembershipRepository(session)
        self._tenants = TenantRepository(session)

    async def standings(self, user_id: uuid.UUID) -> list[Membership]:
        return await self._memberships.list_for_user(user_id)

    async def was_withdrawn(self, user_id: uuid.UUID, tenant_id: uuid.UUID) -> bool:
        return await self._memberships.was_withdrawn(user_id, tenant_id)

    async def workspace(self, tenant_id: uuid.UUID) -> Tenant | None:
        return await self._tenants.get_by_id(tenant_id)

    async def workspaces(self, tenant_ids: list[uuid.UUID]) -> dict[uuid.UUID, Tenant]:
        return await self._tenants.get_many(tenant_ids)

    async def workspace_at(self, slug: str) -> Tenant | None:
        return await self._tenants.get_by_slug(slug)


__all__ = ["MembershipDirectory"]
