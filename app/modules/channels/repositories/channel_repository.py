"""Data access for channel connections and contact identities.

`ConnectionDirectory` is the one deliberately unscoped class here, for the reason
`WhatsAppAccountDirectory` is: resolving a provider's connection identifier is
how an inbound event's workspace is discovered in the first place, so it cannot
be workspace-scoped. It is keyed on the **connection** - never on anything the
sender controls - and it answers "who held this connection when the event
happened", not "who holds it now" (ADR-101). Everything else is tenant-scoped.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import ColumnElement, case, func, or_, select, update

from app.modules.channels.gateway.throughput import SEND_WINDOW
from app.modules.channels.models.channel import (
    MAX_HEALTH_REASON_LENGTH,
    ChannelConnection,
    ConnectionHealth,
)
from app.modules.contacts.models.contact import ContactIdentity
from app.shared.channel import Channel
from app.shared.database.repository import BaseRepository, TenantScopedRepository
from app.shared.observability.logging import get_logger

logger = get_logger(__name__)

# The same bounded reasons the WhatsApp directory writes, so an operator reading
# an event's error sees one vocabulary whatever the channel.
UNKNOWN_CONNECTION = "unknown_number"
LATE_UNOWNED = "historical_owner_unknown"
AMBIGUOUS_OWNERSHIP = "ambiguous_ownership"

# How many claims on one connection the historical walk will look at (ADR-101).
MAX_OWNERSHIP_HISTORY = 50


@dataclass(frozen=True, slots=True)
class ConnectionResolution:
    """Which workspace's connection an event belongs to, or why none does.

    The three failures stay apart for the reason `OwnershipResolution` keeps
    them apart: not ours, ours but nobody's at that instant, and a broken
    invariant are three different things for an operator.
    """

    connection: ChannelConnection | None
    reason: str | None = None

    @classmethod
    def held_by(cls, connection: ChannelConnection) -> ConnectionResolution:
        return cls(connection=connection)

    @classmethod
    def unresolved(cls, reason: str) -> ConnectionResolution:
        return cls(connection=None, reason=reason)


class ConnectionDirectory(BaseRepository[ChannelConnection]):
    """Resolves a provider connection to the workspace that held it. Unscoped by necessity."""

    model = ChannelConnection

    async def live(self, channel: Channel, external_account_id: str) -> ChannelConnection | None:
        """The workspace that holds this connection now, if any. Not how events are routed."""
        return await self._first(
            self._select().where(
                ChannelConnection.channel == channel,
                ChannelConnection.external_account_id == external_account_id,
                ChannelConnection.released_at.is_(None),
            )
        )

    async def holders_of(
        self, channel: Channel, external_account_id: str
    ) -> list[ChannelConnection]:
        """Every claim this connection has carried, newest first, bounded."""
        return await self._all(
            self._select()
            .where(
                ChannelConnection.channel == channel,
                ChannelConnection.external_account_id == external_account_id,
            )
            .order_by(ChannelConnection.ownership_started_at.desc(), ChannelConnection.id.desc())
            .limit(MAX_OWNERSHIP_HISTORY)
        )

    async def owner_at(
        self,
        channel: Channel,
        external_account_id: str,
        instant: datetime,
        *,
        live: ChannelConnection | None = None,
    ) -> ConnectionResolution:
        """The workspace that held this connection when the event happened (ADR-101).

        Never falls back to the current holder across a handover: a message
        with no establishable owner is dropped and counted, because handing it
        to a stranger cannot be undone. An instant outside every claim is
        attributed to the live claim only when every claim this connection has
        ever carried is that same workspace's - then nobody else can be owed it.
        """
        current = live if live is not None else await self.live(channel, external_account_id)
        if current is not None and current.held_at(instant):
            return ConnectionResolution.held_by(current)

        history = await self.holders_of(channel, external_account_id)
        if not history:
            return ConnectionResolution.unresolved(UNKNOWN_CONNECTION)

        matches = [connection for connection in history if connection.held_at(instant)]
        if len(matches) == 1:
            return ConnectionResolution.held_by(matches[0])
        if matches:
            logger.error(
                "channel.ambiguous_connection_ownership",
                extra={
                    "event": "channel.ambiguous_connection_ownership",
                    "channel": channel.value,
                    "claims": len(matches),
                },
            )
            return ConnectionResolution.unresolved(AMBIGUOUS_OWNERSHIP)

        if current is not None and all(
            connection.tenant_id == current.tenant_id for connection in history
        ):
            return ConnectionResolution.held_by(current)
        return ConnectionResolution.unresolved(LATE_UNOWNED)


class ChannelConnectionRepository(TenantScopedRepository[ChannelConnection]):
    """Connections of one workspace."""

    model = ChannelConnection

    def _tenant_filter(self) -> ColumnElement[bool]:
        return ChannelConnection.tenant_id == self.tenant_id

    async def get_by_id(self, connection_id: uuid.UUID) -> ChannelConnection | None:
        return await self._first(self._select().where(ChannelConnection.id == connection_id))

    async def require_by_id(
        self, connection_id: uuid.UUID, *, fresh: bool = True
    ) -> ChannelConnection:
        """This workspace's connection, re-read by default.

        Fresh because the WhatsApp mirror updates this row from a trigger, behind
        the identity map's back: a number disabled a moment ago must read as
        disabled here, not as the copy this session loaded earlier.
        """
        statement = self._select().where(ChannelConnection.id == connection_id)
        if fresh:
            statement = statement.execution_options(populate_existing=True)
        return await self._require(statement)

    async def list_all(
        self, *, channel: Channel | None = None, limit: int = 100
    ) -> list[ChannelConnection]:
        statement = (
            self._select()
            .where(ChannelConnection.released_at.is_(None))
            .order_by(ChannelConnection.created_at.desc(), ChannelConnection.id.desc())
            .limit(limit)
        )
        if channel is not None:
            statement = statement.where(ChannelConnection.channel == channel)
        return await self._all(statement)

    async def record_health(
        self,
        connection_id: uuid.UUID,
        health: ConnectionHealth,
        *,
        reason: str | None = None,
    ) -> bool:
        """Record what the provider said about using this connection. Returns whether it changed.

        A conditional UPDATE, so a healthy connection sending thousands of
        messages writes nothing - and takes no row lock - on any of them; only a
        change of state is a write (OMNI-012).
        """
        result = await self.session.execute(
            update(ChannelConnection)
            .where(
                self._tenant_filter(),
                ChannelConnection.id == connection_id,
                ChannelConnection.health != health,
            )
            .values(
                health=health,
                health_reason=reason[:MAX_HEALTH_REASON_LENGTH] if reason else None,
                health_changed_at=datetime.now(UTC),
            )
            .execution_options(synchronize_session=False)
        )
        return bool(getattr(result, "rowcount", 0))

    async def take_send_allowance(
        self,
        connection_id: uuid.UUID,
        *,
        per_window: int,
        now: datetime,
        may_refuse: bool = True,
    ) -> datetime | None:
        """Admit one send against this connection's allowance, or say when to come back.

        Returns None when the send is admitted and the instant the current
        window reopens when it is not (ADR-123). One conditional UPDATE: a
        window that has run out restarts at `now` with this send as its first,
        and a live one admits while its count is under `per_window`. Concurrent
        callers queue on the row for one statement and re-read it, so the count
        cannot pass the allowance. A refusal writes nothing.

        `may_refuse=False` counts the send whatever the count: a reply to a
        customer spends allowance, so bulk senders see it, and is never refused.
        """
        started = ChannelConnection.send_window_started_at
        expired = or_(started.is_(None), started <= now - SEND_WINDOW)
        conditions = [self._tenant_filter(), ChannelConnection.id == connection_id]
        if may_refuse:
            conditions.append(or_(expired, ChannelConnection.send_window_count < per_window))
        admitted = await self.session.execute(
            update(ChannelConnection)
            .where(*conditions)
            .values(
                send_window_started_at=case((expired, now), else_=started),
                send_window_count=case((expired, 1), else_=ChannelConnection.send_window_count + 1),
            )
            .returning(ChannelConnection.id)
            .execution_options(synchronize_session=False)
        )
        if admitted.scalar_one_or_none() is not None:
            return None
        opened = await self.session.scalar(
            select(started).where(self._tenant_filter(), ChannelConnection.id == connection_id)
        )
        return (opened or now) + SEND_WINDOW


class ConnectionHealthCensus(BaseRepository[ChannelConnection]):
    """Connections by channel, status and health, across the platform - for the gauge only.

    Unscoped because it counts rather than reads anybody's rows, and every
    label it returns is a closed enum value: no connection, workspace or
    provider identifier reaches a metric (ADR-072).
    """

    model = ChannelConnection

    async def counts(self) -> list[tuple[str, str, str, int]]:
        rows = await self.session.execute(
            select(
                ChannelConnection.channel,
                ChannelConnection.status,
                ChannelConnection.health,
                func.count(ChannelConnection.id),
            ).group_by(
                ChannelConnection.channel, ChannelConnection.status, ChannelConnection.health
            )
        )
        return [
            (channel.value, status.value, health.value, int(count))
            for channel, status, health, count in rows.all()
        ]


@dataclass(frozen=True, slots=True)
class Participant:
    """Who a conversation is with: the identity it addresses, the name, the active lead."""

    identity: ContactIdentity
    display_name: str | None
    lead_id: uuid.UUID | None


__all__ = [
    "AMBIGUOUS_OWNERSHIP",
    "LATE_UNOWNED",
    "UNKNOWN_CONNECTION",
    "ChannelConnectionRepository",
    "ConnectionDirectory",
    "ConnectionHealthCensus",
    "ConnectionResolution",
]
