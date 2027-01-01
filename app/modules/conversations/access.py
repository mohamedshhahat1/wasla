"""What other modules may read and record of this one's tables, a function for each need.

The repositories stay private: what is not here, nobody else can do.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.channels.public import ChannelConnection
from app.modules.conversations.models.conversation import (
    Conversation,
    Message,
    MessageDeliveryState,
)
from app.modules.conversations.models.mood import SentimentLabel, raised_priority
from app.modules.conversations.repositories.conversation_repository import (
    ConversationRepository,
    MessageRepository,
    OutboundMessageDirectory,
)
from app.shared.channel import Channel
from app.shared.database.pagination import Cursor


async def find_contact_conversation(
    session: AsyncSession, *, tenant_id: uuid.UUID, contact_id: uuid.UUID, account_id: uuid.UUID
) -> Conversation | None:
    """The conversation this contact has on this connection, if there is one."""
    return await ConversationRepository(session, tenant_id=tenant_id).get_for_contact(
        contact_id=contact_id, account_id=account_id
    )


async def find_conversation(
    session: AsyncSession, conversation_id: uuid.UUID, *, tenant_id: uuid.UUID
) -> Conversation | None:
    """One of this workspace's conversations, if it is one."""
    return await ConversationRepository(session, tenant_id=tenant_id).get_by_id(conversation_id)


async def open_conversation(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    contact_id: uuid.UUID,
    account_id: uuid.UUID,
    channel: Channel | None = None,
    participant_identity_id: uuid.UUID | None = None,
) -> tuple[Conversation, bool]:
    """Returns the conversation and whether it was created."""
    return await ConversationRepository(session, tenant_id=tenant_id).get_or_create(
        contact_id=contact_id,
        account_id=account_id,
        channel=channel,
        participant_identity_id=participant_identity_id,
    )


async def require_conversation(
    session: AsyncSession,
    conversation_id: uuid.UUID,
    *,
    tenant_id: uuid.UUID,
    populate_existing: bool = False,
) -> Conversation:
    """This workspace's conversation, or a tenant-scoped miss."""
    return await ConversationRepository(session, tenant_id=tenant_id).require_by_id(
        conversation_id, populate_existing=populate_existing
    )


async def lock_conversation(
    session: AsyncSession, conversation_id: uuid.UUID, *, tenant_id: uuid.UUID, share: bool = False
) -> Conversation:
    """This workspace's conversation as committed now, locked until the transaction ends."""
    return await ConversationRepository(session, tenant_id=tenant_id).lock_by_id(
        conversation_id, share=share
    )


async def disclosure_marks(
    session: AsyncSession, conversation_id: uuid.UUID, *, tenant_id: uuid.UUID
) -> tuple[datetime | None, datetime | None]:
    """When automation was last disclosed, and when the AI last took over again (OMNI-041)."""
    return await ConversationRepository(session, tenant_id=tenant_id).disclosure_marks(
        conversation_id
    )


async def record_disclosure(
    session: AsyncSession, conversation_id: uuid.UUID, *, tenant_id: uuid.UUID, at: datetime
) -> None:
    """Record a delivered disclosure. Forward only, so a late write never moves it back."""
    await ConversationRepository(session, tenant_id=tenant_id).record_disclosure(
        conversation_id, at=at
    )


async def message_delivery_state(
    session: AsyncSession, message_id: uuid.UUID, *, tenant_id: uuid.UUID
) -> MessageDeliveryState | None:
    """One message's delivery state as committed now, in this workspace (CMP-11)."""
    return await MessageRepository(session, tenant_id=tenant_id).delivery_state(message_id)


async def conversation_messages(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    conversation_id: uuid.UUID,
    limit: int = 50,
    after: Cursor | None = None,
) -> list[Message]:
    """Most recent messages first, in the conversation's own order."""
    return await MessageRepository(session, tenant_id=tenant_id).list_for_conversation(
        conversation_id=conversation_id, limit=limit, after=after
    )


async def latest_inbound_message(
    session: AsyncSession, conversation_id: uuid.UUID, *, tenant_id: uuid.UUID
) -> Message | None:
    """The most recent thing the customer said, by position."""
    return await MessageRepository(session, tenant_id=tenant_id).latest_inbound(conversation_id)


async def find_provider_message(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    connection_id: uuid.UUID,
    provider_message_id: str,
) -> Message | None:
    """The message this provider id names on this connection (ADR-120)."""
    return await MessageRepository(session, tenant_id=tenant_id).find_provider_message(
        connection_id=connection_id, provider_message_id=provider_message_id
    )


async def find_outbound_message(
    session: AsyncSession, provider_message_id: str, *, holders: Sequence[ChannelConnection]
) -> Message | None:
    """The outbound message a status names, among the messages of these claims."""
    return await OutboundMessageDirectory(session).find_by_provider_message_id(
        provider_message_id, holders=holders
    )


def apply_mood(
    conversation: Conversation,
    *,
    label: SentimentLabel,
    score: float,
    intent: str | None,
    confidence: float,
) -> None:
    """Make a reading the conversation's current mood. Priority is raised, never lowered."""
    conversation.sentiment = label
    conversation.sentiment_score = score
    conversation.intent = intent
    conversation.intent_confidence = confidence
    conversation.priority = raised_priority(conversation.priority, label)


__all__ = [
    "apply_mood",
    "conversation_messages",
    "disclosure_marks",
    "find_contact_conversation",
    "find_conversation",
    "find_outbound_message",
    "find_provider_message",
    "latest_inbound_message",
    "lock_conversation",
    "message_delivery_state",
    "open_conversation",
    "record_disclosure",
    "require_conversation",
]
