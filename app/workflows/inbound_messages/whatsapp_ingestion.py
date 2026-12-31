"""Inbound WhatsApp ingestion: Meta's webhook, parsed, then ingested like any channel's.

What this module used to hold - ownership resolution, event storage, projection,
hand-offs, follow-up cancellation, opt-out, settlement - is channel-neutral and
lives in `ChannelIngestionService` (OMNI-006). What stays WhatsApp's is the
parsing, which is the WhatsApp adapter's (`WhatsAppAdapter.parse`), and this
name, which the webhook route and the suites that drive it have always used.

The properties it is responsible for are unchanged and are `ChannelIngestionService`'s
to keep: the workspace is the one that held the number when the event happened
(MSG-01, ADR-101); a stored event that still owes work says so (MSG-02,
ADR-102); a refused message is contained (MEDIA-05); only a new customer
message has consequences (OMNI-005); and nothing Meta sent disappears unseen -
a username sender is a sender (OMNI-002), and what the parser refuses is
counted (OMNI-010).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.agents.turn_queue import AgentQueue
from app.modules.channels.providers.whatsapp.adapter import WhatsAppAdapter
from app.modules.channels.providers.whatsapp.payload import (
    account_alert_events,
    account_update_events,
    capability_events,
    coexistence_deliveries,
    template_status_events,
)
from app.modules.channels.services.messaging_limit_service import MessagingLimitService
from app.modules.channels.services.template_status_updates import apply_template_status_events
from app.modules.media.workers.media_queue import MediaQueue
from app.shared.config.settings import get_settings
from app.workflows.inbound_messages.channel_ingestion import (
    AGENT_NOT_QUEUED,
    MEDIA_NOT_QUEUED,
    ChannelIngestionService,
    IngestionOutcome,
)
from app.workflows.whatsapp_coexistence.coexistence import (
    apply_account_updates,
    store_coexistence_deliveries,
)


class WhatsAppIngestionService:
    """Turns one WhatsApp webhook delivery into stored events and conversation rows.

    The queues are optional. Without them nothing is asked to answer, but
    events are still stored and projected, which is all the projection tests
    need.
    """

    def __init__(
        self,
        *,
        session: AsyncSession,
        queue: AgentQueue | None = None,
        media_queue: MediaQueue | None = None,
    ) -> None:
        self._adapter = WhatsAppAdapter()
        self._session = session
        self._ingestion = ChannelIngestionService(
            session=session,
            adapter=self._adapter,
            queue=queue,
            media_queue=media_queue,
        )

    async def ingest(self, payload: Mapping[str, Any]) -> IngestionOutcome:
        outcome = await self._ingestion.ingest(self._adapter.parse(payload))
        # Template status changes ride the same subscription and signature,
        # and are applied to the registry rather than projected (CMQ-05).
        await apply_template_status_events(self._session, template_status_events(payload))
        # So do a portfolio's messaging limit and Meta's account alerts
        # (LIM-01): applied, never projected. Correct without them - the limit
        # is also read on connect, enable and schedule - only slower to notice.
        capabilities = capability_events(payload)
        alerts = account_alert_events(payload)
        if capabilities or alerts:
            limits = MessagingLimitService(self._session, settings=get_settings())
            await limits.apply_capability_events(capabilities)
            await limits.apply_account_alerts(alerts)
        # Coexistence (ADR-204): history and contacts are captured whole for the
        # onboarding worker (HI-01, CT-01); Meta disconnecting a number is
        # applied to the connections on that Messaging account (AU).
        await store_coexistence_deliveries(self._session, coexistence_deliveries(payload))
        await apply_account_updates(self._session, account_update_events(payload))
        return outcome


__all__ = [
    "AGENT_NOT_QUEUED",
    "MEDIA_NOT_QUEUED",
    "IngestionOutcome",
    "WhatsAppIngestionService",
]
