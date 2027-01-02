"""What other modules may read and record of this one's tables, a function for each need.

The repositories stay private: what is not here, nobody else can do.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.models import AuditLog
from app.modules.audit.repository import AuditLogRepository


async def campaign_activity(
    session: AsyncSession,
    campaign_id: uuid.UUID,
    *,
    tenant_id: uuid.UUID,
    limit: int,
    before: tuple[datetime, uuid.UUID] | None = None,
) -> list[tuple[AuditLog, str | None]]:
    """One campaign's entries, newest first, with each person's name (PG-05)."""
    return await AuditLogRepository(session, tenant_id=tenant_id).campaign_activity(
        campaign_id, limit=limit, before=before
    )


async def latest_entries_about(
    session: AsyncSession, target_types: Sequence[str], *, tenant_id: uuid.UUID, limit: int
) -> list[AuditLog]:
    """A workspace's newest entries about things of these kinds."""
    return await AuditLogRepository(session, tenant_id=tenant_id).latest_about(
        target_types, limit=limit
    )


__all__ = ["campaign_activity", "latest_entries_about"]
