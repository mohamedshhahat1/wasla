"""What billing asks of the modules above it: how much of a plan is in use.

A count is asked for as SQL rather than as a number, so it can be read in the
same statement as what it is compared with: two reads would leave a moment
between them for a turn to be charged in neither (ENT-03).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any, Protocol

from sqlalchemy import ScalarSelect
from sqlalchemy.ext.asyncio import AsyncSession

from app.shared.ports import Port

#: How much of one resource a workspace holds now.
InUse = Callable[[uuid.UUID], ScalarSelect[Any]]


class AITurnsHeld(Protocol):
    """AI turns engaged and not settled, taken in a usage cycle and since `newer_than`."""

    def __call__(
        self, tenant_id: uuid.UUID, *, since: datetime, until: datetime, newer_than: datetime
    ) -> ScalarSelect[Any]: ...


class ReleaseExpiredHolds(Protocol):
    """Let go of one batch of holds taken by `held_before`; the workspace of each."""

    async def __call__(
        self, session: AsyncSession, *, held_before: datetime, now: datetime, limit: int
    ) -> list[uuid.UUID]: ...


agents_in_use: Port[InUse] = Port("billing.agents_in_use")
ai_turns_held: Port[AITurnsHeld] = Port("billing.ai_turns_held")
release_expired_holds: Port[ReleaseExpiredHolds] = Port("billing.release_expired_holds")
storage_in_use: Port[InUse] = Port("billing.storage_in_use")
