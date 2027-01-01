"""Analytics: recording the few events that need it, and reporting on the rest.

`AnalyticsRecorder` is the write side, and it is narrow on purpose: almost
everything a dashboard reports is already a row in a domain table, so the only
events recorded here are the ones that leave no other trace (ADR-028).

`AnalyticsService` is the read side. It composes one report out of the metrics
repository's queries, over the same half-open window usage uses, so a figure on
the analytics page and a figure on the usage page cover exactly the same period.

Shaped exactly like `UsageRecorder`, and for the same reasons: synchronous, no
I/O, staged in the caller's transaction. A handoff that rolled back did not
happen, and an event written on its own connection would say it did.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.analytics.access import conversation_events, event_counts
from app.modules.analytics.models import AnalyticsEvent, AnalyticsEventType
from app.modules.analytics.totals import EventCount
from app.modules.reporting.repositories.metrics_repository import (
    CampaignMetrics,
    ChannelMetrics,
    ConversationMetrics,
    LeadMetrics,
    MessageMetrics,
    SentimentMetrics,
    TenantMetricsRepository,
)
from app.modules.usage.service import UsageWindow, resolve_window


@dataclass(frozen=True, slots=True)
class TenantAnalytics:
    """One workspace's numbers for one window.

    Grouped rather than flattened, because the groups are how a dashboard is
    laid out and a flat bag of thirty fields makes every consumer invent its
    own grouping.
    """

    window: UsageWindow
    conversations: ConversationMetrics
    messages: MessageMetrics
    leads: LeadMetrics
    sentiment: SentimentMetrics
    campaigns: CampaignMetrics
    handoffs: tuple[EventCount, ...] = ()
    channels: tuple[ChannelMetrics, ...] = ()


class AnalyticsService:
    """Reports on one workspace."""

    def __init__(self, session: AsyncSession, *, tenant_id: uuid.UUID) -> None:
        self._metrics = TenantMetricsRepository(session, tenant_id=tenant_id)
        self._session = session
        self._tenant_id = tenant_id

    async def report(
        self,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> TenantAnalytics:
        """Every figure for a window.

        Several queries rather than one, and deliberately so: each is an
        indexed range scan over one workspace's rows, and a single query
        joining messages to leads to sentiment would produce a plan nobody can
        read and a cartesian product somebody eventually has to debug.
        """
        window = resolve_window(since=since, until=until)
        bounds = {"since": window.since, "until": window.until}
        return TenantAnalytics(
            window=window,
            conversations=await self._metrics.conversations(**bounds),
            messages=await self._metrics.messages(**bounds),
            leads=await self._metrics.leads(**bounds),
            sentiment=await self._metrics.sentiment(**bounds),
            campaigns=await self._metrics.campaigns(**bounds),
            channels=tuple(await self._metrics.channels(**bounds)),
            handoffs=tuple(
                await event_counts(
                    self._session,
                    since=window.since,
                    until=window.until,
                    event_types=[AnalyticsEventType.HANDOFF],
                    tenant_id=self._tenant_id,
                )
            ),
        )

    async def conversation_history(
        self,
        conversation_id: uuid.UUID,
        *,
        limit: int = 50,
    ) -> list[AnalyticsEvent]:
        """Why this one conversation ended up where it did."""
        return await conversation_events(
            self._session, conversation_id, limit=limit, tenant_id=self._tenant_id
        )
