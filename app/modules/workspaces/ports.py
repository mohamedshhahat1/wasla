"""What a workspace asks of the modules above it when its own settings change."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncSession

from app.shared.ports import Port

#: Make what waits for this workspace's quiet hours due now; how many there were.
#: Asked when the window or the workspace's zone changes, in that transaction.
ReleaseQuietWaits = Callable[[AsyncSession, uuid.UUID], Awaitable[int]]

release_quiet_campaigns: Port[ReleaseQuietWaits] = Port("workspaces.release_quiet_campaigns")
release_quiet_follow_ups: Port[ReleaseQuietWaits] = Port("workspaces.release_quiet_follow_ups")
