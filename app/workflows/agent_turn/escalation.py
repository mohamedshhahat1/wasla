"""Deciding what a customer's mood means for the conversation.

Three things happen here, and only the first involves a provider:

1. The newest thing the customer said is read, once.
2. The reading is stored and the conversation's current state updated.
3. If the workspace's agent is configured to, the conversation is handed to a
   person and the agent stops replying.

Order matters more than any of them. This runs before the agent composes a
reply, not after, because an escalation that arrives second means the AI already
answered an angry customer - which is the failure the feature exists to prevent.

Losing a reading must never cost a customer their reply. Every provider failure
here is contained and logged, and the turn continues without a reading.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Final

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.agents.repositories.sentiment_repository import SentimentRepository
from app.modules.agents.services.sentiment_reader import SentimentAnalyzer, SentimentReading
from app.modules.analytics.models import AnalyticsSource
from app.modules.analytics.recorder import AnalyticsRecorder
from app.modules.conversations.models.conversation import Conversation, ConversationMode, Message
from app.modules.conversations.models.mood import (
    ConversationPriority,
    SentimentLabel,
    is_at_least,
    raised_priority,
)
from app.modules.conversations.repositories.conversation_repository import (
    ConversationRepository,
    MessageRepository,
)
from app.modules.conversations.services.inbox_service import InboxService
from app.modules.media.repositories.media_repository import MediaRepository
from app.modules.usage.service import AI_PURPOSE_SENTIMENT, UsageRecorder
from app.shared.database.session import released
from app.shared.exceptions import ConflictError, ExternalServiceError, RateLimitedError
from app.shared.observability.logging import get_logger

logger = get_logger(__name__)

# A model's self-reported confidence is weakly calibrated, so it is used as a
# floor and never as evidence. Below this, a reading still updates the current
# state - a flag on an inbox costs nothing if it is wrong - but it does not stop
# an agent from replying. Silencing an agent on a guess is the expensive
# mistake, because the customer is then waiting on a person who was never told.
MIN_ESCALATION_CONFIDENCE: Final = 0.6

# Conversation.handoff_reason is String(200).
MAX_HANDOFF_REASON_LENGTH: Final = 200


@dataclass(frozen=True, slots=True)
class SentimentOutcome:
    """What assessing one conversation concluded.

    `reading` is None whenever nothing was judged - no provider configured, no
    customer message, or a provider that could not be reached. None of those are
    failures the caller should act on, which is why they share one shape.
    """

    reading: SentimentReading | None = None
    escalated: bool = False
    # False when a stored reading was reused. Distinguishes "this message was
    # analysed just now" from "this message was analysed on an earlier attempt",
    # which is what stops a retried job paying for a second inference.
    analysed: bool = False
    # True when this reading would have escalated but a colleague took the
    # conversation over while the classifier was reading it. The takeover
    # stands, and the turn is the colleague's rather than an escalation (CRM-02).
    superseded: bool = False

    @property
    def blocks_reply(self) -> bool:
        """Whether the agent must stay silent because a person now owns this."""
        return self.escalated or self.superseded


@dataclass(frozen=True, slots=True)
class PendingAssessment:
    """A message ready to classify: what `prepare` read, for `classify` and `apply`."""

    conversation: Conversation
    conversation_id: uuid.UUID
    message: Message
    text: str
    threshold: SentimentLabel | None


class SentimentService:
    """Reads the mood of one workspace's conversations and acts on it."""

    def __init__(
        self,
        *,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        analyzer: SentimentAnalyzer | None = None,
    ) -> None:
        self._session = session
        self._tenant_id = tenant_id
        # Optional for the same reason embeddings are: a deployment without a
        # provider must still answer customers, and a test exercising the rules
        # should not have to stand one up.
        self._analyzer = analyzer
        self._conversations = ConversationRepository(session, tenant_id=tenant_id)
        self._messages = MessageRepository(session, tenant_id=tenant_id)
        self._media = MediaRepository(session, tenant_id=tenant_id)
        self._readings = SentimentRepository(session, tenant_id=tenant_id)
        self._usage = UsageRecorder(session, tenant_id=tenant_id)
        self._analytics = AnalyticsRecorder(session, tenant_id=tenant_id)

    async def assess(
        self,
        *,
        conversation_id: uuid.UUID,
        escalation_sentiment: SentimentLabel | None,
        subject: Message | None = None,
    ) -> SentimentOutcome:
        """Judge one customer message and apply what it implies.

        `escalation_sentiment` is the agent's configured threshold, passed in
        rather than looked up: the agent that will answer is the agent whose
        rules apply, and only the caller knows which one that is. None disables
        automatic handoff while still taking the reading.

        `subject` is the message to judge. The agent turn passes the newest
        customer message in the history it is about to answer, so the mood that
        gates a reply is the mood of what that reply is to; without one, the
        newest customer message on the conversation is read.

        Losing the reading never costs the customer the reply. A provider
        failure is contained, and so is a failure *storing* the reading (AI-04):
        it is written in a savepoint of its own, and a database error there
        rolls back the reading and nothing else.
        """
        prepared = await self.prepare(
            conversation_id=conversation_id,
            escalation_sentiment=escalation_sentiment,
            subject=subject,
        )
        if isinstance(prepared, SentimentOutcome):
            return prepared
        # The connection goes back to the pool for the length of the call.
        # Everything `prepare` did only read, so the commit `released` performs
        # writes nothing; what it buys is that a classification taking a second
        # does not hold a connection for a second (ADR-080).
        async with released(self._session):
            reading = await self.classify(prepared)
        return await self.apply(prepared, reading)

    async def prepare(
        self,
        *,
        conversation_id: uuid.UUID,
        escalation_sentiment: SentimentLabel | None,
        subject: Message | None = None,
    ) -> PendingAssessment | SentimentOutcome:
        """Everything before the classification: database reads only.

        Returns the outcome directly when there is nothing to classify - a
        person owns the conversation, the message was judged already, there is
        no analyzer or no words - and otherwise what `classify` and `apply` need.
        Split from `assess` so a caller may overlap `classify`, which is HTTP and
        nothing else, with another HTTP call (RQ-20): the session is touched only
        here and in `apply`, never concurrently.
        """
        conversation = await self._conversations.require_by_id(conversation_id)
        if conversation.mode is ConversationMode.HUMAN:
            # A person already owns it. There is nothing left to escalate, and
            # paying for an inference to say so would be spending money on a
            # decision that has been made.
            return SentimentOutcome()

        message = (
            subject if subject is not None else await self._messages.latest_inbound(conversation_id)
        )
        if message is None:
            return SentimentOutcome()

        stored = await self._readings.get_for_message(message.id)
        if stored is not None:
            # Already judged on an earlier attempt. Re-applying would be a no-op
            # at best, and at worst would re-escalate a conversation a colleague
            # had deliberately handed back to the AI without the customer having
            # said anything new.
            return SentimentOutcome(escalated=stored.escalated)

        if self._analyzer is None:
            return SentimentOutcome()

        text = await self._customer_words(message.id, body=message.body)
        if not text:
            # A photograph with no caption. What is in it is a description this
            # system wrote, not something the customer said, and reading a mood
            # off our own prose would be inventing a signal.
            return SentimentOutcome()
        return PendingAssessment(
            conversation=conversation,
            conversation_id=conversation_id,
            message=message,
            text=text,
            threshold=escalation_sentiment,
        )

    async def classify(self, pending: PendingAssessment) -> SentimentReading | None:
        """The provider call, and nothing else: no session, no database (RQ-20).

        A provider failure is contained here - a reading is an enhancement; the
        reply is the product, and losing the first must not cost the second -
        and comes back as None.
        """
        if self._analyzer is None:
            return None
        try:
            return await self._analyzer.read(pending.text)
        except (ExternalServiceError, RateLimitedError):
            logger.warning(
                "sentiment.unavailable",
                extra={"conversation_id": str(pending.conversation_id)},
            )
            return None

    async def apply(
        self, pending: PendingAssessment, reading: SentimentReading | None
    ) -> SentimentOutcome:
        """Store the reading and act on it: escalate, prioritise, meter."""
        if reading is None:
            return SentimentOutcome()
        conversation_id = pending.conversation_id
        try:
            # A savepoint of its own, so a failure storing the reading unwinds
            # the reading and leaves the turn's session usable. The flush is
            # inside the block on purpose: an error has to surface here, where
            # it is contained, rather than at a commit three frames away.
            async with self._session.begin_nested():
                outcome = await self._persist(
                    pending.conversation,
                    conversation_id=conversation_id,
                    message=pending.message,
                    reading=reading,
                    threshold=pending.threshold,
                )
                await self._session.flush()
        except (SQLAlchemyError, ConflictError):
            logger.warning(
                "sentiment.persistence_failed",
                extra={
                    "event": "sentiment.persistence_failed",
                    "conversation_id": str(conversation_id),
                },
            )
            outcome = SentimentOutcome()

        # Metered here rather than by the caller, because the caller never sees
        # this call: an assessment is a provider request of its own, on a model
        # of its own, and folding it into the agent turn's figures would hide a
        # cost from the workspace paying it. Metered whatever became of the
        # reading, too - a reading that could not be stored was still paid for.
        #
        # Cost, and only cost (AI-02). The customer's allowance is one turn,
        # reserved by the worker before this runs; a classification is part of
        # that turn and must never be able to spend the allowance itself.
        self._usage.ai_request(
            input_tokens=reading.usage.input_tokens,
            output_tokens=reading.usage.output_tokens,
            model=reading.model,
            conversation_id=conversation_id,
            purpose=AI_PURPOSE_SENTIMENT,
        )
        return outcome

    async def _persist(
        self,
        conversation: Conversation,
        *,
        conversation_id: uuid.UUID,
        message: Message,
        reading: SentimentReading,
        threshold: SentimentLabel | None,
    ) -> SentimentOutcome:
        """Store a reading and apply it - unless another turn stored this one first.

        Recorded before it is applied. Two turns on one conversation can judge
        the same message at once, and only one of them may act on it: the loser
        follows the winner's decision instead of writing a second escalation, a
        second analytics handoff and a second set of conversation fields over
        the first (AI-04).
        """
        escalated = self._should_escalate(reading, threshold=threshold)
        stored, created = await self._readings.record(
            message_id=message.id,
            conversation_id=conversation_id,
            label=reading.label,
            score=reading.score,
            intent=reading.intent,
            confidence=reading.confidence,
            escalated=escalated,
            model=reading.model,
        )
        if not created:
            logger.info(
                "sentiment.reading_already_recorded",
                extra={
                    "event": "sentiment.reading_already_recorded",
                    "conversation_id": str(conversation_id),
                },
            )
            return SentimentOutcome(escalated=stored.escalated)

        superseded = False
        if escalated:
            # Through the one transition every handoff uses, and *before* the
            # reading is applied: the transition re-reads the conversation under
            # a lock, which is the point, and would overwrite unflushed fields.
            #
            # "Not human" was checked at the top of this method, a whole
            # provider call ago. A colleague who took the conversation over
            # while the classifier was reading used to have their reason
            # replaced by "Escalated automatically" and a second handoff
            # counted (CRM-02). The transition succeeds only if the row is
            # still the AI's; if it is not, the colleague's takeover stands and
            # this reading records that it escalated nothing.
            transition = await InboxService(
                session=self._session, tenant_id=self._tenant_id
            ).hand_off(
                conversation_id=conversation_id,
                reason=_reason(reading),
                source=AnalyticsSource.SENTIMENT,
            )
            if not transition.changed:
                escalated = False
                superseded = True
                stored.escalated = False
        self._apply(conversation, reading)

        logger.info(
            "sentiment.escalated" if escalated else "sentiment.recorded",
            extra={
                "conversation_id": str(conversation_id),
                "sentiment": reading.label.value,
                "priority": conversation.priority.value,
                "intent": reading.intent,
                "confidence": round(reading.confidence, 2),
                "escalated": escalated,
            },
        )
        return SentimentOutcome(
            reading=reading,
            escalated=escalated,
            analysed=True,
            superseded=superseded,
        )

    async def set_priority(
        self,
        *,
        conversation_id: uuid.UUID,
        priority: ConversationPriority,
    ) -> Conversation:
        """Set the priority by hand.

        The only way it comes down. Automatic assessment raises priority and
        never lowers it, so returning a conversation to the ordinary queue is a
        decision a person makes once they have looked at it.
        """
        conversation = await self._conversations.require_by_id(conversation_id)
        conversation.priority = priority
        logger.info(
            "conversation.priority_changed",
            extra={"conversation_id": str(conversation_id), "priority": priority.value},
        )
        return conversation

    async def _customer_words(self, message_id: uuid.UUID, *, body: str | None) -> str:
        """What the customer actually said, transcribed speech included.

        A voice note is words the customer chose, so its transcript is analysed
        like any other message. A description of a photograph is not - that is
        this system's own prose, and judging a mood from it would be reading our
        inference back as evidence.
        """
        parts = [(body or "").strip()]
        media = await self._media.get_for_message(message_id)
        if media is not None and media.is_voice and media.transcript:
            parts.append(media.transcript.strip())
        return "\n".join(part for part in parts if part)

    def _should_escalate(
        self,
        reading: SentimentReading,
        *,
        threshold: SentimentLabel | None,
    ) -> bool:
        if threshold is None:
            return False
        if not is_at_least(reading.label, threshold):
            return False
        return reading.confidence >= MIN_ESCALATION_CONFIDENCE

    def _apply(self, conversation: Conversation, reading: SentimentReading) -> None:
        conversation.sentiment = reading.label
        conversation.sentiment_score = reading.score
        conversation.intent = reading.intent
        conversation.intent_confidence = reading.confidence
        conversation.priority = raised_priority(conversation.priority, reading.label)


def _reason(reading: SentimentReading) -> str:
    """One line for the colleague picking this up.

    It says the handoff was automatic. A person taking over a conversation needs
    to know whether a customer asked for them or a classifier decided, because
    those call for entirely different opening words.
    """
    detail = f" about {reading.intent}" if reading.intent else ""
    return f"Escalated automatically: the customer sounds {reading.label.value}{detail}."[
        :MAX_HANDOFF_REASON_LENGTH
    ]
