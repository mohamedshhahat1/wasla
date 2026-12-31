"""What a workspace asks of the modules above it when its settings or its members change."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.identity.models.user import User
from app.shared.ports import Port

#: Make what waits for this workspace's quiet hours due now; how many there were.
#: Asked when the window or the workspace's zone changes, in that transaction.
ReleaseQuietWaits = Callable[[AsyncSession, uuid.UUID], Awaitable[int]]

release_quiet_campaigns: Port[ReleaseQuietWaits] = Port("workspaces.release_quiet_campaigns")
release_quiet_follow_ups: Port[ReleaseQuietWaits] = Port("workspaces.release_quiet_follow_ups")


class ReleaseDepartingMember(Protocol):
    """Let go of everything open that a removed member owns here (CRM-11).

    `actor` is who removed them - themselves, when they left. Asked after the
    membership row is written, in the transaction that revokes it.
    """

    async def __call__(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        actor: User | None,
    ) -> object: ...


release_departing_member: Port[ReleaseDepartingMember] = Port("workspaces.release_departing_member")
