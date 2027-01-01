"""What other modules may read and record of this one's tables, a function for each need.

The repositories stay private: what is not here, nobody else can do.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.usage.models import UsageEventType
from app.modules.usage.repository import PlatformUsageRepository, UsageEventRepository
from app.modules.usage.totals import TenantUsageTotal, UsageTotal


async def platform_usage_totals(
    session: AsyncSession, *, since: datetime | None = None, until: datetime | None = None
) -> list[UsageTotal]:
    """Sum every meter across the platform for a window."""
    return await PlatformUsageRepository(session).totals(since=since, until=until)


async def usage_by_workspace(
    session: AsyncSession,
    *,
    since: datetime | None = None,
    until: datetime | None = None,
    event_types: Sequence[UsageEventType] | None = None,
    tenant_ids: Sequence[uuid.UUID] | None = None,
) -> list[TenantUsageTotal]:
    """Per-workspace totals, for the table a platform dashboard shows."""
    return await PlatformUsageRepository(session).by_tenant(
        since=since, until=until, event_types=event_types, tenant_ids=tenant_ids
    )


async def usage_totals(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    since: datetime | None = None,
    until: datetime | None = None,
    event_types: Iterable[UsageEventType] | None = None,
) -> list[UsageTotal]:
    """Sum every meter over a window, in one query."""
    return await UsageEventRepository(session, tenant_id=tenant_id).totals(
        since=since, until=until, event_types=event_types
    )


__all__ = ["platform_usage_totals", "usage_by_workspace", "usage_totals"]
