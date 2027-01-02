"""What other modules may read and record of this one's tables, a function for each need.

The repositories stay private: what is not here, nobody else can do.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.channels.models.channel import ChannelConnection, ConnectionHealth
from app.modules.channels.models.channel_event import ChannelEvent, ChannelEventKind
from app.modules.channels.models.whatsapp import WhatsAppAccount
from app.modules.channels.models.whatsapp_template import WhatsAppTemplate
from app.modules.channels.repositories.channel_event_repository import (
    ChannelEventRepository,
    InboundEventSweep,
    StoredEvent,
)
from app.modules.channels.repositories.channel_repository import (
    ChannelConnectionRepository,
    ConnectionDirectory,
)
from app.modules.channels.repositories.template_repository import WhatsAppTemplateRepository
from app.modules.channels.repositories.whatsapp_repository import WhatsAppAccountRepository
from app.modules.channels.rules.connection_resolution import ConnectionResolution
from app.shared.channel import Channel


async def require_connection(
    session: AsyncSession, connection_id: uuid.UUID, *, tenant_id: uuid.UUID, fresh: bool = True
) -> ChannelConnection:
    """This workspace's connection, re-read by default."""
    return await ChannelConnectionRepository(session, tenant_id=tenant_id).require_by_id(
        connection_id, fresh=fresh
    )


async def find_connection(
    session: AsyncSession, connection_id: uuid.UUID, *, tenant_id: uuid.UUID
) -> ChannelConnection | None:
    """One of this workspace's connections, if it is one."""
    return await ChannelConnectionRepository(session, tenant_id=tenant_id).get_by_id(connection_id)


async def record_connection_health(
    session: AsyncSession,
    connection_id: uuid.UUID,
    health: ConnectionHealth,
    *,
    tenant_id: uuid.UUID,
    reason: str | None = None,
) -> bool:
    """Record what the provider said about using this connection. Returns whether it changed."""
    return await ChannelConnectionRepository(session, tenant_id=tenant_id).record_health(
        connection_id, health, reason=reason
    )


async def take_send_allowance(
    session: AsyncSession,
    connection_id: uuid.UUID,
    *,
    tenant_id: uuid.UUID,
    per_window: int,
    now: datetime,
    may_refuse: bool = True,
) -> datetime | None:
    """Admit one send against this connection's allowance, or say when to come back."""
    return await ChannelConnectionRepository(session, tenant_id=tenant_id).take_send_allowance(
        connection_id, per_window=per_window, now=now, may_refuse=may_refuse
    )


async def store_channel_event(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    connection_id: uuid.UUID,
    channel: Channel,
    event_id: str,
    kind: ChannelEventKind,
    payload: dict[str, Any],
    received_at: datetime,
) -> StoredEvent:
    """Store an event once per connection. Race-safe; never raises for a duplicate."""
    return await ChannelEventRepository(session, tenant_id=tenant_id).store(
        connection_id=connection_id,
        channel=channel,
        event_id=event_id,
        kind=kind,
        payload=payload,
        received_at=received_at,
    )


def mark_event_processed(event: ChannelEvent) -> ChannelEvent:
    """Every handoff this event needed has been made (MSG-02)."""
    return ChannelEventRepository.mark_processed(event)


def mark_event_failed(event: ChannelEvent, *, reason: str) -> ChannelEvent:
    """Can never be processed, and no retry will change that. Terminal."""
    return ChannelEventRepository.mark_failed(event, reason=reason)


def mark_event_unprocessed(
    event: ChannelEvent, *, reason: str, at: datetime | None = None
) -> ChannelEvent:
    """Stored, and something downstream did not happen: left for the sweep (ADR-102)."""
    return ChannelEventRepository.mark_unprocessed(event, reason=reason, at=at)


async def connection_owner_at(
    session: AsyncSession,
    channel: Channel,
    external_account_id: str,
    instant: datetime,
    *,
    live: ChannelConnection | None = None,
) -> ConnectionResolution:
    """The workspace that held this connection when the event happened (ADR-101)."""
    return await ConnectionDirectory(session).owner_at(
        channel, external_account_id, instant, live=live
    )


async def live_connection(
    session: AsyncSession, channel: Channel, external_account_id: str
) -> ChannelConnection | None:
    """The workspace that holds this connection now, if any. Not how events are routed."""
    return await ConnectionDirectory(session).live(channel, external_account_id)


async def connection_holders(
    session: AsyncSession, channel: Channel, external_account_id: str
) -> list[ChannelConnection]:
    """Every claim this connection has carried, newest first, bounded."""
    return await ConnectionDirectory(session).holders_of(channel, external_account_id)


async def claim_deliveries(
    session: AsyncSession,
    kind: ChannelEventKind,
    *,
    after: tuple[datetime, uuid.UUID] | None,
    now: datetime,
    limit: int,
) -> list[ChannelEvent]:
    """One page of the Coexistence deliveries due for projection, every workspace's."""
    return await InboundEventSweep(session).claim_deliveries(
        kind, after=after, now=now, limit=limit
    )


async def claim_unprocessed_events(
    session: AsyncSession, *, older_than: datetime, limit: int
) -> list[ChannelEvent]:
    """Events still owing work, oldest first, locked so one sweeper gets each."""
    return await InboundEventSweep(session).claim_unprocessed(older_than=older_than, limit=limit)


async def require_whatsapp_account(
    session: AsyncSession, account_id: uuid.UUID, *, tenant_id: uuid.UUID
) -> WhatsAppAccount:
    """This workspace's WhatsApp account, or a tenant-scoped miss."""
    return await WhatsAppAccountRepository(session, tenant_id=tenant_id).require_by_id(account_id)


async def find_whatsapp_account(
    session: AsyncSession, account_id: uuid.UUID, *, tenant_id: uuid.UUID
) -> WhatsAppAccount | None:
    """One of this workspace's WhatsApp accounts, if it is one."""
    return await WhatsAppAccountRepository(session, tenant_id=tenant_id).get_by_id(account_id)


async def require_template(
    session: AsyncSession, template_id: uuid.UUID, *, tenant_id: uuid.UUID
) -> WhatsAppTemplate:
    """This workspace's template, or a tenant-scoped miss."""
    return await WhatsAppTemplateRepository(session, tenant_id=tenant_id).require_by_id(template_id)


async def find_template(
    session: AsyncSession, template_id: uuid.UUID, *, tenant_id: uuid.UUID
) -> WhatsAppTemplate | None:
    """One of this workspace's templates, if it is one."""
    return await WhatsAppTemplateRepository(session, tenant_id=tenant_id).get_by_id(template_id)


async def find_template_by_name(
    session: AsyncSession, *, tenant_id: uuid.UUID, name: str, language: str
) -> WhatsAppTemplate | None:
    """The same template, on whichever of the workspace's accounts has it."""
    return await WhatsAppTemplateRepository(session, tenant_id=tenant_id).find_anywhere(
        name=name, language=language
    )


async def template_marks_opt_out(
    session: AsyncSession, *, tenant_id: uuid.UUID, account_id: uuid.UUID, payload: str
) -> bool:
    """Whether a template on this number marks `payload` as the marketing opt-out (OMNI-030)."""
    return await WhatsAppTemplateRepository(session, tenant_id=tenant_id).marks_opt_out_payload(
        account_id=account_id, payload=payload
    )


__all__ = [
    "claim_deliveries",
    "claim_unprocessed_events",
    "connection_holders",
    "connection_owner_at",
    "find_connection",
    "find_template",
    "find_template_by_name",
    "find_whatsapp_account",
    "live_connection",
    "mark_event_failed",
    "mark_event_processed",
    "mark_event_unprocessed",
    "record_connection_health",
    "require_connection",
    "require_template",
    "require_whatsapp_account",
    "store_channel_event",
    "take_send_allowance",
    "template_marks_opt_out",
]
