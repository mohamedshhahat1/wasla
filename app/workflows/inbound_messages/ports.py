"""What a WhatsApp delivery hands to the coexistence workflow."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.channels.providers.whatsapp.payload import AccountUpdateEvent, CoexistenceDelivery
from app.shared.ports import Port

#: Capture a number's history and contacts as received (HI-01, CT-01).
StoreCoexistence = Callable[[AsyncSession, Sequence[CoexistenceDelivery]], Awaitable[object]]
#: Apply what Meta says happened to a Messaging account to its numbers (AU).
ApplyAccountUpdates = Callable[[AsyncSession, Sequence[AccountUpdateEvent]], Awaitable[object]]

store_coexistence: Port[StoreCoexistence] = Port("inbound_messages.store_coexistence")
apply_account_updates: Port[ApplyAccountUpdates] = Port("inbound_messages.apply_account_updates")
