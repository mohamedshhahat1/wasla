"""The sweep that finishes inbound events whose handoff never reached a queue.

A webhook that cannot reach Redis still answers `200`, and that is correct: a
non-2xx would make Meta retry the whole delivery and eventually disable the
subscription, so a Redis outage must not become a webhook outage. What was
missing was the other half of that trade. The message was stored and visible in
the inbox, no worker had been told about it, deduplication discarded Meta's
later redelivery without re-queueing anything, and no query, metric or command
could find it afterwards. The runbook told an operator to requeue those
conversations; there was nothing to requeue them with (MSG-02).

**Every channel's events, by one sweep** (OMNI-007). The log is channel-neutral,
and so is this: an adapter that stores its events there gets recovery without
a line of its own.

This is that mechanism. The event log's `state` now means something -
`PROCESSED` is "projected *and* every handoff it needed was accepted", not
merely "a row exists" - and this loop claims what is still `RECEIVED` and
finishes it (ADR-102).

**Recovery re-derives; it does not replay.** Replaying a stored webhook as if
it were new would re-project the message, re-cancel follow-ups and re-meter the
delivery. Instead each event is asked what it is still missing - is the message
there, does its file still need reading, does its conversation still need an
agent turn - and only that is done.

**Two of these running is safe.** Rows are claimed with `FOR UPDATE SKIP
LOCKED` and marked in the same transaction that holds the lock, so two sweepers
looking at one event produce one agent turn between them. That matters more
here than anywhere else in this file: the thing being recovered ends in a
message to somebody's customer, and recovering it twice is the duplicate reply
the whole delivery design exists to prevent.

**The residual window is the same one the webhook already accepts.** The job is
published before the transaction commits, so a commit that then fails leaves a
job whose event is still `RECEIVED` and a later sweep will publish a second.
The alternative - commit first, publish after - turns a crash into permanent
silence, which is the failure this worker exists to remove. ADR-089 made that
trade on the inbound path and this follows it rather than inventing a second
answer.

**A job Redis accepted and then lost is the other half** (ARCH-02). Its event
is `PROCESSED`, so the pass above never sees it - but the turn it was for is
recorded as owed, and the second pass runs what nobody is running. Up to
`AGENT_TURN_RECOVERY_MAX_AGE_SECONDS` the AI answers late; past it a colleague
is asked to, because an old question answered by a machine can be worse than
one answered by a person.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from redis.exceptions import RedisError
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.agents.public import (
    AgentJob,
    AgentQueue,
    AgentTurn,
    TurnOutcome,
    answered_since,
    end_lost_turn,
    owe_turn,
    take_lost_turns,
)
from app.modules.analytics.public import AnalyticsSource
from app.modules.channels.contracts import MessageKind, MessageOrigin
from app.modules.channels.public import (
    ChannelEvent,
    ChannelEventKind,
    claim_unprocessed_events,
    find_connection,
    mark_event_failed,
    mark_event_processed,
    mark_event_unprocessed,
)
from app.modules.conversations.public import (
    ConversationStatus,
    InboxService,
    MessageDirection,
    find_provider_message,
)
from app.modules.media.public import (
    MediaJob,
    MediaQueue,
    MediaStatus,
    media_of_message,
    media_release_horizon,
)
from app.shared.config.settings import Settings
from app.shared.database.session import Database
from app.shared.exceptions import NotFoundError
from app.shared.observability.logging import get_logger
from app.shared.observability.telemetry import record_agent_turn_recovery
from app.shared.redis import RedisClient

logger = get_logger(__name__)

# How long between sweeps. Recovery is not urgent in the way a reply is - the
# outage that caused it is usually minutes long - and a tighter loop would
# query constantly on a deployment where this finds nothing, which is every
# healthy deployment.
POLL_SECONDS = 60.0

# How old an event must be before the sweep will touch it. An event stored a
# second ago has not failed; it is being processed by the request that stored
# it, whose transaction has not committed. Comfortably longer than a webhook
# request can take, so the sweep never races the path it is backing up.
GRACE_SECONDS = 300.0

# How many events one pass claims. Bounded so a long outage is drained over
# several passes rather than in one transaction holding hundreds of row locks.
BATCH_LIMIT = 100

# Why an event was given up on. Bounded tokens, like the reasons ingestion
# writes: this column is printed by the operator command and shipped in logs.
PROJECTION_MISSING = "projection_missing"
RECOVERY_FAILED = "recovery_failed"

# Why a lost turn went to a colleague instead of the AI. A code, then a
# sentence the inbox can show.
LOST_TURN_HANDOFF_REASON = (
    "AI_REPLY_DELAYED: this message was not answered in time, so a person needs to answer."
)


@dataclass(frozen=True, slots=True)
class RecoveryOutcome:
    """What one pass did. Returned so a test can assert on it directly."""

    claimed: int = 0
    agent_jobs: int = 0
    media_jobs: int = 0
    completed: int = 0
    still_owing: int = 0
    abandoned: int = 0


@dataclass(frozen=True, slots=True)
class LostTurnOutcome:
    """What one pass over the turns nobody is running did (ARCH-02)."""

    republished: int = 0
    publish_failed: int = 0
    handed_over: int = 0
    closed: int = 0


class InboundRecoveryWorker:
    """Finishes stored inbound events that never reached a queue."""

    def __init__(
        self,
        *,
        database: Database,
        redis: RedisClient,
        settings: Settings,
        poll_seconds: float = POLL_SECONDS,
        grace_seconds: float = GRACE_SECONDS,
        batch_limit: int = BATCH_LIMIT,
    ) -> None:
        self._database = database
        self._settings = settings
        self._poll_seconds = poll_seconds
        self._grace = timedelta(seconds=grace_seconds)
        self._batch_limit = batch_limit
        timeout = settings.queue_visibility_timeout_seconds
        self._agent_queue = AgentQueue(redis.client, visibility_timeout_seconds=timeout)
        self._media_queue = MediaQueue(redis.client, visibility_timeout_seconds=timeout)
        self._running = False
        self._stopping = asyncio.Event()

    async def run_forever(self) -> None:
        """Sweep until asked to stop."""
        self._running = True
        self._stopping.clear()
        logger.info("inbound_recovery.worker_started")
        while self._running:
            try:
                await self.run_once()
            except Exception:
                # A sweep that fails must not kill the loop. The events it did
                # not reach are still `RECEIVED`, so the next pass finds them.
                logger.exception("inbound_recovery.sweep_failed")
            try:
                await self.recover_lost_turns()
            except Exception:
                # The turns are still owed, and the pass after the horizon
                # finds them again.
                logger.exception("inbound_recovery.lost_turns_failed")
            try:
                await asyncio.wait_for(self._stopping.wait(), timeout=self._poll_seconds)
            except TimeoutError:
                continue
        logger.info("inbound_recovery.worker_stopped")

    def stop(self) -> None:
        self._running = False
        self._stopping.set()

    async def run_once(self, *, now: datetime | None = None) -> RecoveryOutcome:
        """Claim what is still owed and finish as much of it as Redis allows.

        One transaction for the whole batch, unlike the follow-up sweep. That
        is the right shape here for the opposite reason: nothing in this pass
        talks to a provider, so no lock is held across a network call that
        could stall, and holding the locks until the marks commit is exactly
        what stops a second sweeper duplicating the work.
        """
        moment = now or datetime.now(UTC)
        agent_jobs = media_jobs = completed = still_owing = abandoned = 0

        async with self._database.session() as session:
            events = await claim_unprocessed_events(
                session,
                older_than=moment - self._grace,
                limit=self._batch_limit,
            )
            if not events:
                return RecoveryOutcome()

            for event in events:
                try:
                    async with session.begin_nested():
                        resolution = await self._recover(session, event)
                except Exception as error:
                    if isinstance(error, DBAPIError) and error.connection_invalidated:
                        raise
                    # One event nobody can work out is set aside by itself: the sweep
                    # is every workspace's, and the others' customers are waiting too.
                    await session.refresh(event)
                    logger.error(
                        "inbound_recovery.event_failed",
                        extra={
                            "event": "inbound_recovery.event_failed",
                            "whatsapp_event_id": str(event.id),
                            "reason": type(error).__name__,
                        },
                    )
                    resolution = _Resolution(owing=f"{RECOVERY_FAILED}:{type(error).__name__}")
                if resolution.abandon is not None:
                    mark_event_failed(event, reason=resolution.abandon)
                    abandoned += 1
                    continue
                if resolution.owing is not None:
                    mark_event_unprocessed(event, reason=resolution.owing)
                    still_owing += 1
                    continue
                agent_jobs += resolution.agent_jobs
                media_jobs += resolution.media_jobs
                mark_event_processed(event)
                completed += 1

        outcome = RecoveryOutcome(
            claimed=len(events),
            agent_jobs=agent_jobs,
            media_jobs=media_jobs,
            completed=completed,
            still_owing=still_owing,
            abandoned=abandoned,
        )
        if outcome.claimed:
            logger.warning(
                "inbound_recovery.swept",
                extra={
                    "event": "inbound_recovery.swept",
                    "claimed": outcome.claimed,
                    "agent_jobs": outcome.agent_jobs,
                    "media_jobs": outcome.media_jobs,
                    "still_owing": outcome.still_owing,
                    "abandoned": outcome.abandoned,
                },
            )
        return outcome

    async def recover_lost_turns(self, *, now: datetime | None = None) -> LostTurnOutcome:
        """Run again, or hand to a colleague, every owed turn with no live job.

        Stamped and committed before anything is published, like the media
        release's sweep: the stamp stops the next pass publishing a turn whose
        job is merely queued, and one envelope too many is still one turn.
        """
        moment = now or datetime.now(UTC)
        horizon = media_release_horizon(self._settings)
        async with self._database.session() as session:
            lost = await take_lost_turns(
                session, published_before=moment - horizon, now=moment, limit=self._batch_limit
            )
            await session.commit()
        if not lost:
            return LostTurnOutcome()

        oldest = moment - timedelta(seconds=self._settings.agent_turn_recovery_max_age_seconds)
        republished = publish_failed = handed_over = closed = 0
        for turn in lost:
            ended = await self._end_lost_turn(turn, moment=moment, too_old=turn.created_at < oldest)
            if ended is TurnOutcome.HANDED_OFF:
                handed_over += 1
                continue
            if ended is not None:
                closed += 1
                continue
            try:
                await self._agent_queue.enqueue(
                    AgentJob(
                        tenant_id=turn.tenant_id,
                        conversation_id=turn.conversation_id,
                        trigger_message_id=turn.trigger_message_id,
                    )
                )
            except RedisError:
                publish_failed += 1
            else:
                republished += 1

        outcome = LostTurnOutcome(
            republished=republished,
            publish_failed=publish_failed,
            handed_over=handed_over,
            closed=closed,
        )
        await record_agent_turn_recovery(
            republished=republished, publish_failed=publish_failed, handed_over=handed_over
        )
        logger.warning(
            "inbound_recovery.lost_turns",
            extra={
                "event": "inbound_recovery.lost_turns",
                "republished": republished,
                "publish_failed": publish_failed,
                "handed_over": handed_over,
                "closed": closed,
            },
        )
        return outcome

    async def _end_lost_turn(
        self, turn: AgentTurn, *, moment: datetime, too_old: bool
    ) -> TurnOutcome | None:
        """End a lost turn the AI should not answer, or None if it should.

        Answered meanwhile - by a colleague, or by the turn of a later message,
        which read this one too - it is owed nothing. Too old, a colleague is
        asked instead.
        """
        async with self._database.session() as session:
            inbox = InboxService(session=session, tenant_id=turn.tenant_id)
            try:
                conversation = await inbox.get_conversation(turn.conversation_id)
            except NotFoundError:
                # Erased since the turn was taken, and the turn with it.
                return TurnOutcome.SUPPRESSED_CLOSED
            if conversation.status is ConversationStatus.CLOSED:
                ending = TurnOutcome.SUPPRESSED_CLOSED
            elif await answered_since(session, turn):
                ending = TurnOutcome.NOTHING_TO_ANSWER
            elif too_old:
                ending = TurnOutcome.HANDED_OFF
            else:
                return None
            if not await end_lost_turn(session, turn, stamped=moment, outcome=ending):
                # A worker took it up since: it is that worker's to finish.
                return TurnOutcome.NOTHING_TO_ANSWER
            if ending is TurnOutcome.HANDED_OFF:
                await inbox.hand_off(
                    conversation_id=turn.conversation_id,
                    reason=LOST_TURN_HANDOFF_REASON,
                    source=AnalyticsSource.SYSTEM,
                )
        return ending

    async def _recover(self, session: AsyncSession, event: ChannelEvent) -> _Resolution:
        """Work out what this event is still missing, and supply it.

        Every branch is a question about the current state of the database
        rather than about what the original request did, which is what makes
        running this twice harmless: the second pass finds the work already
        done and completes the event without repeating it.
        """
        if event.kind is not ChannelEventKind.MESSAGE:
            # A status projects onto a message and queues nothing, and an echo
            # of the business's own send is never a customer's turn. Reaching
            # here means the request that stored it died before marking it, or
            # that it predates this state machine existing; nothing is owed.
            return _Resolution()

        # The message this event projected onto: on the event's own connection
        # (ADR-120), and a customer's. A row with the id that is not - Wasla's
        # own send - is not this event's to recover (OMNI-005).
        message = await find_provider_message(
            session,
            connection_id=event.account_id,
            provider_message_id=event.event_id,
            tenant_id=event.tenant_id,
        )
        if message is not None and (
            message.direction is not MessageDirection.INBOUND
            or message.origin is not MessageOrigin.CUSTOMER
        ):
            message = None
        if message is None:
            # The projection and the event insert share one transaction, so
            # this should be unreachable. It is recorded rather than repaired
            # because inventing a message row from a stored payload is a
            # guess, and a guess about a customer's words is worse than an
            # event an operator has to look at.
            logger.error(
                "inbound_recovery.projection_missing",
                extra={
                    "event": "inbound_recovery.projection_missing",
                    "whatsapp_event_id": str(event.id),
                },
            )
            return _Resolution(abandon=PROJECTION_MISSING)

        files = await media_of_message(session, message.id, tenant_id=event.tenant_id)
        if files:
            # Every file still pending, not only the first: a message may carry
            # several (OMNI-009). One the worker has picked up or finished is
            # left alone.
            pending = [media for media in files if media.status is MediaStatus.PENDING]
            try:
                for media in pending:
                    await self._media_queue.enqueue(
                        MediaJob(tenant_id=event.tenant_id, media_id=media.id)
                    )
            except RedisError:
                return _Resolution(owing="media_enqueue_failed")
            return _Resolution(media_jobs=len(pending))

        if message.kind is MessageKind.UNSUPPORTED:
            # Nothing to answer. Enqueueing a turn here is the cost MSG-19
            # describes: one billed inference told a customer sent
            # `[unsupported]`, answering a message with no content.
            return _Resolution()

        connection = await find_connection(session, event.account_id, tenant_id=event.tenant_id)
        if connection is None or connection.released_at is not None:
            # The workspace no longer holds this connection, so a reply could
            # not leave the building. Recorded, not answered.
            return _Resolution()

        await owe_turn(
            session,
            tenant_id=event.tenant_id,
            conversation_id=message.conversation_id,
            trigger_message_id=message.id,
        )
        try:
            await self._agent_queue.enqueue(
                AgentJob(
                    tenant_id=event.tenant_id,
                    conversation_id=message.conversation_id,
                    # The message the stored event projected onto, which is the
                    # same row the webhook would have named had it got this far.
                    # Publishing this event twice therefore publishes one turn
                    # twice rather than two turns (WQ-01).
                    trigger_message_id=message.id,
                )
            )
        except RedisError:
            return _Resolution(owing="agent_enqueue_failed")
        return _Resolution(agent_jobs=1)


@dataclass(frozen=True, slots=True)
class _Resolution:
    """What recovering one event produced.

    `owing` means Redis is still refusing and the event must stay claimable.
    `abandon` means no future pass will do better, so the event stops being
    swept and starts being an operator's problem - which is a smaller problem
    than an event swept for ever.
    """

    agent_jobs: int = 0
    media_jobs: int = 0
    owing: str | None = None
    abandon: str | None = None


def unprocessed_since(now: datetime, *, grace_seconds: float = GRACE_SECONDS) -> datetime:
    """The cutoff both the sweep and the gauge use, so they agree.

    An operator alerted on a backlog and an operator running the sweep must be
    looking at the same set of events; two independently chosen thresholds
    would make the alert fire on work the sweep considers in flight.
    """
    return now - timedelta(seconds=grace_seconds)


__all__ = [
    "BATCH_LIMIT",
    "GRACE_SECONDS",
    "LOST_TURN_HANDOFF_REASON",
    "POLL_SECONDS",
    "InboundRecoveryWorker",
    "LostTurnOutcome",
    "RecoveryOutcome",
    "unprocessed_since",
]
