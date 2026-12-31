"""What the channels module asks of the modules above it when a connection's state changes."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.shared.ports import Port

#: Make what waits for this portfolio's daily limit due now; how many there were.
ReleaseLimitWaits = Callable[[AsyncSession, uuid.UUID], Awaitable[int]]


class CancelWaitingFollowUps(Protocol):
    """Cancel what waits on a connection that is being disabled; how many there were."""

    async def __call__(
        self, session: AsyncSession, *, tenant_id: uuid.UUID, connection_id: uuid.UUID
    ) -> int: ...


release_limit_waits: Port[ReleaseLimitWaits] = Port("channels.release_limit_waits")
cancel_waiting_follow_ups: Port[CancelWaitingFollowUps] = Port("channels.cancel_waiting_follow_ups")
