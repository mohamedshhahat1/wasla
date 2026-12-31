"""What contacts asks of the modules above it."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.shared.channel import Channel
from app.shared.ports import Port


class StopReminders(Protocol):
    """End the automatic reminders to somebody who opted out of `channel`; how many runs."""

    async def __call__(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        contact_id: uuid.UUID,
        channel: Channel,
    ) -> int: ...


class CreditOptOut(Protocol):
    """Note a customer's own opt-out on the campaign that reached them last, if one did."""

    async def __call__(
        self, session: AsyncSession, *, tenant_id: uuid.UUID, contact_id: uuid.UUID, at: datetime
    ) -> bool: ...


stop_reminders: Port[StopReminders] = Port("contacts.stop_reminders")
credit_opt_out: Port[CreditOptOut] = Port("contacts.credit_opt_out")


#: The conversations a contact is in.
ConversationsOf = Callable[[AsyncSession, uuid.UUID, uuid.UUID], Awaitable[Sequence[uuid.UUID]]]

#: When a contact last wrote, in any conversation; None if never.
LastWrote = Callable[[AsyncSession, uuid.UUID, uuid.UUID], Awaitable[datetime | None]]

#: Both take the workspace, then the contact.
conversations_of: Port[ConversationsOf] = Port("contacts.conversations_of")
last_wrote: Port[LastWrote] = Port("contacts.last_wrote")
