"""What a lead asks of the modules above it."""

from __future__ import annotations

import uuid
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.shared.ports import Port


class LeadClosed(Protocol):
    """Won or lost: the automatic reminders to that contact end; how many runs (FUS-06)."""

    async def __call__(
        self, session: AsyncSession, *, tenant_id: uuid.UUID, contact_id: uuid.UUID
    ) -> int: ...


lead_closed: Port[LeadClosed] = Port("leads.lead_closed")
