"""What other modules may read and record of this one's tables, a function for each need.

The repositories stay private: what is not here, nobody else can do.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.analytics.models import AnalyticsEvent, AnalyticsEventType
from app.modules.analytics.repository import AnalyticsEventRepository
from app.modules.analytics.totals import EventCount


async def conversation_events(
    session: AsyncSession, conversation_id: uuid.UUID, *, tenant_id: uuid.UUID, limit: int = 50
) -> list[AnalyticsEvent]:
    """The history of one conversation, newest first."""
    return await AnalyticsEventRepository(session, tenant_id=tenant_id).list_for_conversation(
        conversation_id, limit=limit
    )


async def event_counts(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    since: datetime | None = None,
    until: datetime | None = None,
    event_types: Iterable[AnalyticsEventType] | None = None,
) -> list[EventCount]:
    """Counts per event type and source over a half-open window."""
    return await AnalyticsEventRepository(session, tenant_id=tenant_id).counts(
        since=since, until=until, event_types=event_types
    )


__all__ = ["conversation_events", "event_counts"]
