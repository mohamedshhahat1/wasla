"""What a conversation asks of the modules above it as it moves.

Each is asked in the transaction of the change it is about, so a takeover and
the nudges it cancels, or a reply and the reminder it starts, happen together
or not at all.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Protocol

from sqlalchemy import ScalarSelect
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.modules.channels.gateway.registry import ChannelRegistry
from app.modules.conversations.models.conversation import Conversation, Message
from app.shared.channel import Channel
from app.shared.ports import Port


class TakenOver(Protocol):
    """A colleague took it from the AI: its nudges and reminders stop; how many nudges."""

    async def __call__(
        self, session: AsyncSession, *, tenant_id: uuid.UUID, conversation_id: uuid.UUID
    ) -> int: ...


class RemindersEnd(Protocol):
    """Its automatic reminders stop, if any were running."""

    async def __call__(
        self, session: AsyncSession, *, tenant_id: uuid.UUID, conversation_id: uuid.UUID
    ) -> None: ...


class Replied(Protocol):
    """The business answered: the moment a workspace's reminders count from (FUS-02)."""

    async def __call__(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        conversation: Conversation,
        channels: ChannelRegistry,
        at: datetime,
    ) -> None: ...


taken_over: Port[TakenOver] = Port("conversations.taken_over")
assigned: Port[RemindersEnd] = Port("conversations.assigned")
closed: Port[RemindersEnd] = Port("conversations.closed")
replied: Port[Replied] = Port("conversations.replied")


class CustomerWrote(Protocol):
    """A new message from the customer: a reply to the campaign that reached them, if one did."""

    async def __call__(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        contact_id: uuid.UUID,
        account_id: uuid.UUID,
        at: datetime,
    ) -> bool: ...


customer_wrote: Port[CustomerWrote] = Port("conversations.customer_wrote")


class DeliveryFailed(Protocol):
    """A provider reported a message as failed: what its code means beyond the message (CMP-10)."""

    async def __call__(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        message: Message,
        channel: Channel,
        code: int | None,
        at: datetime | None = None,
    ) -> None: ...


delivery_failed: Port[DeliveryFailed] = Port("conversations.delivery_failed")


Column = InstrumentedAttribute[uuid.UUID]

#: The open lead of the contact a query is on, as SQL, so a page of an inbox stays
#: one statement. Takes the query's own workspace and contact columns.
OpenLead = Callable[[Column, Column], ScalarSelect[uuid.UUID]]

open_lead: Port[OpenLead] = Port("conversations.open_lead")
