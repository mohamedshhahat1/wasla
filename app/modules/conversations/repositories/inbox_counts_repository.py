"""Which conversations still wait for an answer, and how many each inbox view holds.

Waiting for an answer is not the same as unread. A conversation the AI answered may
still be unread by the team, and one a member opened and left may be read and still
unanswered. What decides it is the transcript: the customer's newest message has no
reply after it.

A reply is anything the business said to this customer: a member's, the AI's, a
follow-up's, or one sent from outside Wasla. A campaign is addressed to an audience
rather than to the customer's question, so it answers nothing; neither does a send
that failed. Imported history is never waiting and answers nothing: it was settled
before the number was connected (ADR-204).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Final

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.modules.channels.contracts import MessageOrigin, MessageStatus
from app.modules.conversations.models.conversation import (
    Conversation,
    ConversationStatus,
    Message,
    MessageDirection,
)
from app.modules.conversations.repositories.read_state_repository import has_unread

#: What answers a customer. Named rather than "anything but a campaign", so an origin
#: added later is a decision here and not an answer by default.
REPLIES: Final = (
    MessageOrigin.HUMAN,
    MessageOrigin.AGENT,
    MessageOrigin.FOLLOW_UP,
    MessageOrigin.EXTERNAL,
)


def awaiting_reply(conversation: type[Conversation] = Conversation) -> ColumnElement[bool]:
    """Whether the customer's newest message has no reply after it."""
    asked = aliased(Message)
    reply = aliased(Message)
    answered_up_to = (
        select(reply.sequence)
        .where(
            reply.conversation_id == conversation.id,
            reply.tenant_id == conversation.tenant_id,
            reply.direction == MessageDirection.OUTBOUND,
            reply.origin.in_(REPLIES),
            reply.status != MessageStatus.FAILED,
            reply.imported.is_(False),
        )
        # Backwards through the transcript's own index, stopping at the first.
        .order_by(reply.sequence.desc())
        .limit(1)
        .correlate(conversation)
        .scalar_subquery()
    )
    return (
        select(asked.id)
        .where(
            asked.conversation_id == conversation.id,
            asked.tenant_id == conversation.tenant_id,
            asked.direction == MessageDirection.INBOUND,
            asked.imported.is_(False),
            # Taken back by the customer: there is nothing left to answer.
            asked.revoked_at.is_(None),
            asked.sequence > func.coalesce(answered_up_to, 0),
        )
        .correlate(conversation)
        .exists()
    )


@dataclass(frozen=True, slots=True)
class InboxCounts:
    """Conversations not closed, by the view they belong to."""

    open: int
    unread: int
    awaiting_reply: int
    mine: int
    unassigned: int


class InboxCountsRepository:
    """The numbers over one workspace's inbox."""

    def __init__(self, session: AsyncSession, *, tenant_id: uuid.UUID) -> None:
        self._session = session
        self._tenant_id = tenant_id

    async def counts(self, *, viewer_id: uuid.UUID) -> InboxCounts:
        """Every view's size in one statement, so the numbers are of one moment."""
        row = (
            await self._session.execute(
                select(
                    func.count(),
                    func.count().filter(has_unread()),
                    func.count().filter(awaiting_reply()),
                    func.count().filter(Conversation.assigned_to_id == viewer_id),
                    func.count().filter(Conversation.assigned_to_id.is_(None)),
                )
                .select_from(Conversation)
                .where(
                    Conversation.tenant_id == self._tenant_id,
                    Conversation.status != ConversationStatus.CLOSED,
                )
            )
        ).one()
        return InboxCounts(
            open=int(row[0]),
            unread=int(row[1]),
            awaiting_reply=int(row[2]),
            mine=int(row[3]),
            unassigned=int(row[4]),
        )


__all__ = ["REPLIES", "InboxCounts", "InboxCountsRepository", "awaiting_reply"]
