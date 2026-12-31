"""How a customer sounds, and how urgent that makes the conversation."""

from __future__ import annotations

from enum import StrEnum
from typing import Final

from app.shared.database.enum_types import _enum_type


class SentimentLabel(StrEnum):
    """How a customer's message reads.

    `ANGRY` is deliberately separate from `NEGATIVE` rather than folded into a
    score. "This is broken" and "this is the third time I have asked" call for
    different handling, and a business configuring escalation needs to be able
    to say which one it means.
    """

    POSITIVE = "positive"
    NEUTRAL = "neutral"
    NEGATIVE = "negative"
    ANGRY = "angry"


class ConversationPriority(StrEnum):
    """How urgently a conversation wants a person's attention.

    Three values, not five. Priority exists to sort one inbox, and a scale finer
    than a person can act on is a scale nobody maintains.
    """

    NORMAL = "normal"
    HIGH = "high"
    URGENT = "urgent"


# Severity order, used to compare a reading against the threshold an agent is
# configured with. Written out rather than inferred from declaration order,
# because reordering the enum for any other reason would silently change which
# conversations escalate.
SENTIMENT_SEVERITY: Final[dict[SentimentLabel, int]] = {
    SentimentLabel.POSITIVE: 0,
    SentimentLabel.NEUTRAL: 1,
    SentimentLabel.NEGATIVE: 2,
    SentimentLabel.ANGRY: 3,
}

PRIORITY_RANK: Final[dict[ConversationPriority, int]] = {
    ConversationPriority.NORMAL: 0,
    ConversationPriority.HIGH: 1,
    ConversationPriority.URGENT: 2,
}

# What a reading raises the conversation to. Absent labels leave it alone: a
# cheerful message is not a reason to touch a priority somebody set.
SENTIMENT_PRIORITY: Final[dict[SentimentLabel, ConversationPriority]] = {
    SentimentLabel.NEGATIVE: ConversationPriority.HIGH,
    SentimentLabel.ANGRY: ConversationPriority.URGENT,
}

MAX_INTENT_LENGTH: Final = 120

SENTIMENT_LABEL_TYPE = _enum_type(SentimentLabel, name="sentiment_label")
CONVERSATION_PRIORITY_TYPE = _enum_type(ConversationPriority, name="conversation_priority")


def is_at_least(label: SentimentLabel, threshold: SentimentLabel) -> bool:
    """Whether `label` is as severe as `threshold`, or worse."""
    return SENTIMENT_SEVERITY[label] >= SENTIMENT_SEVERITY[threshold]


def raised_priority(
    current: ConversationPriority,
    label: SentimentLabel,
) -> ConversationPriority:
    """The priority a reading implies, never below what is already set.

    Sentiment raises priority and never lowers it. A customer who was furious
    five minutes ago and is now merely terse has not stopped being a problem,
    and a conversation quietly demoted out of somebody's queue is one nobody
    ever looks at again. Lowering it is a person's decision, made through the
    API.
    """
    implied = SENTIMENT_PRIORITY.get(label)
    if implied is None or PRIORITY_RANK[implied] <= PRIORITY_RANK[current]:
        return current
    return implied
