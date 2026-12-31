"""What follow-ups do when something below them changes: the answers to other modules' ports."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.follow_ups.models.follow_up import FollowUp, FollowUpDeferReason, FollowUpStatus
from app.modules.follow_ups.models.follow_up_sequence import SequenceEndReason
from app.modules.follow_ups.services.follow_up_sequences import SequenceService
from app.modules.follow_ups.services.follow_up_service import FollowUpService
from app.shared.channel import Channel


async def release_follow_up_quiet_waits(
    session: AsyncSession, tenant_id: uuid.UUID, *, now: datetime | None = None
) -> int:
    """Make every follow-up of this workspace waiting for quiet hours due now (FQH-03).

    Called when the window is edited or switched off and when the workspace's
    zone changes, in that transaction. The next sweep asks the window again -
    it waits to the new end, or sends - so nothing here decides whether it is
    night. A claimed row is left to its worker. The campaign equivalent is
    `release_quiet_waits`, which touches campaigns only.
    """
    moment = now or datetime.now(UTC)
    result = await session.execute(
        update(FollowUp)
        .where(
            FollowUp.tenant_id == tenant_id,
            FollowUp.status == FollowUpStatus.PENDING,
            FollowUp.deferred_reason == FollowUpDeferReason.QUIET_HOURS.value,
            FollowUp.claim_token.is_(None),
            FollowUp.message_id.is_(None),
            FollowUp.scheduled_at > moment,
        )
        .values(scheduled_at=moment)
        .execution_options(synchronize_session=False)
    )
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


async def cancel_for_connection(
    session: AsyncSession, *, tenant_id: uuid.UUID, connection_id: uuid.UUID
) -> int:
    """Cancel the nudges waiting on a connection being disabled (ENT-14); how many."""
    return await FollowUpService(session=session, tenant_id=tenant_id).cancel_for_connection(
        connection_id=connection_id
    )


async def stop_for_opt_out(
    session: AsyncSession, *, tenant_id: uuid.UUID, contact_id: uuid.UUID, channel: Channel
) -> int:
    """End the sequences to somebody who opted out of `channel` (FUS-06); how many."""
    return await SequenceService(session, tenant_id=tenant_id).stop_contact(
        contact_id, SequenceEndReason.OPTED_OUT, channel=channel.value
    )


__all__ = [
    "cancel_for_connection",
    "release_follow_up_quiet_waits",
    "stop_for_opt_out",
]
