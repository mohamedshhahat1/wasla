"""How a customer sounds, and how urgent that makes their conversation.

One row per inbound message that was analysed, plus the current reading carried
on the conversation itself. The split is the same one media makes and for the
same reasons: `messages` is the table every conversation read touches, and the
readings need a history that a single current value cannot hold.

What each side is for:

- `Conversation.sentiment` and friends: the state an inbox sorts and filters by.
- `MessageSentiment`: what was concluded about one message, when, and by which
  model - the record that answers "why was this escalated" after the fact, and
  the time series analytics will count.

The unique constraint on `message_id` is the idempotency key. An agent job that
is retried must not pay for a second inference on a message already read, and it
is that constraint rather than a check in a service that guarantees it.
"""

from __future__ import annotations

import uuid

from sqlalchemy import Boolean, Float, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.modules.conversations.models.mood import (
    MAX_INTENT_LENGTH,
    SENTIMENT_LABEL_TYPE,
    SentimentLabel,
)
from app.shared.database.base import Base, TenantScopedMixin, TimestampMixin, UUIDPrimaryKeyMixin


class MessageSentiment(Base, UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin):
    """What was concluded about one inbound message."""

    __tablename__ = "message_sentiments"
    # Restated, not inherited: see TenantScopedMixin.
    __table_args__ = (
        UniqueConstraint("message_id", name="uq_message_sentiments_message_id"),
        Index("ix_message_sentiments_tenant_id", "tenant_id"),
        Index("ix_message_sentiments_tenant_id_label", "tenant_id", "label"),
        Index("ix_message_sentiments_conversation_id", "conversation_id"),
        # Analytics: readings in a window, and the unhappy conversations
        # among them. The label index answers a different question.
        Index("ix_message_sentiments_tenant_id_created_at", "tenant_id", "created_at"),
    )

    message_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("messages.id", ondelete="CASCADE"),
        nullable=False,
    )
    # Denormalised for the same reason the media row denormalises it: the
    # per-conversation history is read without joining back through messages.
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
    )
    label: Mapped[SentimentLabel] = mapped_column(SENTIMENT_LABEL_TYPE, nullable=False)
    # -1 for as negative as it gets, +1 for as positive. Stored alongside the
    # label rather than instead of it, because the label is what rules are
    # written against and the score is what a chart is drawn from.
    score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    intent: Mapped[str | None] = mapped_column(String(MAX_INTENT_LENGTH), nullable=True)
    # The model's own estimate, 0 to 1. Weakly calibrated by nature, so it is
    # used only as a floor below which nothing is escalated - never as evidence
    # that a reading is right.
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    escalated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Provenance. Readings taken by different models are not comparable, and a
    # workspace that changes model will see its numbers move for that reason
    # alone; without this there is no way to tell that from a change in mood.
    model: Mapped[str | None] = mapped_column(String(100), nullable=True)
