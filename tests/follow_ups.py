"""Every follow-up operation of one workspace in one object, for tests.

The application keeps them apart: `FollowUpScheduling`, `FollowUpCancelling` and
`FollowUpSending`. A test usually schedules what it then cancels or sends.
"""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.channels.gateway.registry import ChannelRegistry
from app.modules.conversations.public import MessagingService
from app.modules.follow_ups.services.follow_up_cancelling import FollowUpCancelling
from app.modules.follow_ups.services.follow_up_scheduling import FollowUpScheduling
from app.modules.follow_ups.services.follow_up_sending import FollowUpSending
from app.shared.config.settings import Settings
from app.shared.storage.storage import MediaStorage


class FollowUpService(FollowUpScheduling, FollowUpCancelling, FollowUpSending):
    """Schedules, cancels and sends."""

    def __init__(
        self,
        *,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        settings: Settings | None = None,
        messaging: MessagingService | None = None,
        channels: ChannelRegistry | None = None,
        storage: MediaStorage | None = None,
    ) -> None:
        FollowUpSending.__init__(
            self,
            session=session,
            tenant_id=tenant_id,
            settings=settings,
            messaging=messaging,
            channels=channels,
            storage=storage,
        )


__all__ = ["FollowUpService"]
