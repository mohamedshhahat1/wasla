"""What follow-ups do when something below them changes: the answers to other modules' ports."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.channels.gateway.registry import ChannelRegistry
from app.modules.conversations.models.conversation import Conversation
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


async def conversation_taken_over(
    session: AsyncSession, *, tenant_id: uuid.UUID, conversation_id: uuid.UUID
) -> int:
    """Cancel the agent's waiting nudges and end the reminders; how many nudges (PD-CRM-1)."""
    cancelled = await FollowUpService(
        session=session, tenant_id=tenant_id
    ).cancel_agent_follow_ups_for_conversation(
        conversation_id=conversation_id, reason="A colleague took the conversation over."
    )
    await conversation_assigned(session, tenant_id=tenant_id, conversation_id=conversation_id)
    return cancelled


async def conversation_assigned(
    session: AsyncSession, *, tenant_id: uuid.UUID, conversation_id: uuid.UUID
) -> None:
    await SequenceService(session, tenant_id=tenant_id).stop_conversation(
        conversation_id, SequenceEndReason.HUMAN_TOOK_OVER
    )


async def conversation_closed(
    session: AsyncSession, *, tenant_id: uuid.UUID, conversation_id: uuid.UUID
) -> None:
    await SequenceService(session, tenant_id=tenant_id).stop_conversation(
        conversation_id, SequenceEndReason.CONVERSATION_CLOSED
    )


async def conversation_replied(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    conversation: Conversation,
    channels: ChannelRegistry,
    at: datetime,
) -> None:
    await SequenceService(session, tenant_id=tenant_id, channels=channels).on_outbound_reply(
        conversation, at=at
    )


async def lead_closed(session: AsyncSession, *, tenant_id: uuid.UUID, contact_id: uuid.UUID) -> int:
    """End the sequences to a contact whose lead was won or lost, on every channel; how many."""
    return await SequenceService(session, tenant_id=tenant_id).stop_contact(
        contact_id, SequenceEndReason.LEAD_CLOSED
    )


__all__ = [
    "cancel_for_connection",
    "conversation_assigned",
    "conversation_closed",
    "conversation_replied",
    "conversation_taken_over",
    "lead_closed",
    "release_follow_up_quiet_waits",
    "stop_for_opt_out",
]
