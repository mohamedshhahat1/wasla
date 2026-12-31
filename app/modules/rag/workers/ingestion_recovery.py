"""The sweep that hands outstanding indexing work back to a worker - and only that.

It began as the sweeper for uploads whose ingestion job never reached Redis
(WQ-03): `KnowledgeService._enqueue` logs a `RedisError` and swallows it, because
the document is already committed and failing the request would throw away an
upload over a moment of Redis trouble. Something had to find those.

What it found as well was every document whose ingestion had *failed*, because a
failure was never recorded and every broken document still looked `pending` -
and it re-queued each of them every sixty seconds, for ever, at five provider
calls a time (RAG-01). Recovery meant "anything old and pending".

**It now means "owed an attempt, and allowed one".** The eligibility predicate
is `IndexingSweep.claim_due`, and it admits exactly three things: a pending
generation never retried and older than the grace period (the lost job this was
built for), a pending generation whose backoff has passed, and a processing
generation whose lease has lapsed (a worker that died). Never a failed one;
never one past its attempt budget; never one in a suspended or deleted
workspace (RAG-10). A document that fails permanently is `FAILED` after one
attempt and this sweep never looks at it again; one that fails transiently comes
back a bounded number of times and then is `FAILED` as `retry_exhausted`.

**Two of these running is safe.** `FOR UPDATE SKIP LOCKED` divides the backlog,
and the claim a worker makes admits one worker per generation whatever the queue
holds - a duplicate job costs one short transaction and no provider call.

**The grace period is not decoration.** A document committed a second ago has
not failed - the request that committed it is very likely publishing its job at
that moment - and claiming it would race the path this exists to back up.

It also closes the other half of `appendfsync everysec`: an unclean host crash can
lose up to a second of Redis writes, including a published ingestion job.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from redis.exceptions import RedisError

from app.modules.rag.ingestion.document_indexing import CLAIM_LEASE, MAX_INDEXING_ATTEMPTS
from app.modules.rag.ingestion.queue import IngestionJob, IngestionQueue
from app.modules.rag.repository import IndexingSweep, KnowledgeGapSweep
from app.shared.config.settings import Settings
from app.shared.database.session import Database
from app.shared.observability.logging import get_logger
from app.shared.redis import RedisClient

logger = get_logger(__name__)

# How long between sweeps. Recovery is not urgent in the way a reply is - a
# document nobody has searched for yet is waiting rather than failing - and a
# tighter loop would query constantly on a deployment where this finds nothing,
# which is every healthy deployment.
POLL_SECONDS = 60.0

# How old a document must be before the sweep will touch it. Comfortably longer
# than an upload request can take, so the sweep never races the path it is
# backing up. Five minutes, matching the inbound sweeper, because an operator
# reading two backlogs should not have to hold two thresholds in their head.
GRACE_SECONDS = 300.0

# How many documents one pass claims. Bounded so a long outage is drained over
# several passes rather than in one transaction holding hundreds of row locks.
BATCH_LIMIT = 100


@dataclass(frozen=True, slots=True)
class IngestionRecoveryOutcome:
    """What one pass did. Returned so a test can assert on it directly."""

    claimed: int = 0
    queued: int = 0
    still_owing: int = 0


class IngestionRecoveryWorker:
    """Re-queues documents that were committed and never handed to a worker."""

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
        self._poll_seconds = poll_seconds
        self._grace = timedelta(seconds=grace_seconds)
        self._batch_limit = batch_limit
        self._queue = IngestionQueue(
            redis.client,
            visibility_timeout_seconds=settings.queue_visibility_timeout_seconds,
        )
        # A job queued within this long is still on its way (FX-1.9).
        self._visibility = timedelta(seconds=settings.queue_visibility_timeout_seconds)
        self._gap_retention = timedelta(days=settings.rag_gap_retention_days)
        self._running = False
        self._stopping = asyncio.Event()

    async def run_forever(self) -> None:
        """Sweep until asked to stop."""
        self._running = True
        self._stopping.clear()
        logger.info("ingestion_recovery.worker_started")
        while self._running:
            try:
                await self.run_once()
            except Exception:
                # A sweep that fails must not kill the loop. The documents it
                # did not reach are still `PENDING`, so the next pass finds
                # them - which is the whole shape of this worker.
                logger.exception("ingestion_recovery.sweep_failed")
            try:
                await asyncio.wait_for(self._stopping.wait(), timeout=self._poll_seconds)
            except TimeoutError:
                continue
        logger.info("ingestion_recovery.worker_stopped")

    async def _expire_gaps(self, moment: datetime) -> None:
        """The knowledge-gap report's retention (RQ-27): rows past it, a batch a pass.

        Whether or not the report is enabled now: rows written while it was
        are kept no longer than the retention either way.
        """
        try:
            async with self._database.session() as session:
                expired = await KnowledgeGapSweep(session).expire(
                    older_than=moment - self._gap_retention
                )
        except Exception:
            logger.exception("knowledge.gap_retention_failed")
            return
        if expired:
            logger.info("knowledge.gaps_expired", extra={"rows": expired})

    def stop(self) -> None:
        self._running = False
        self._stopping.set()

    async def run_once(self, *, now: datetime | None = None) -> IngestionRecoveryOutcome:
        """Claim what is owed an attempt and publish as much as Redis allows.

        The generation's own state stays the durable record, and the worker's
        claim is what advances it. The sweep stamps only `last_enqueued_at` on
        what it queued - not a state, a "sent at" the claim clears - so the next
        pass does not queue it again while the job is still within the queue's
        visibility timeout (FX-1.9, RV-18). Once that window passes unclaimed,
        the job is presumed lost and the generation is owed a send again.

        A generation Redis still refuses is not stamped and is claimed again next
        pass, which is exactly what should happen; the gauges keep it visible.
        """
        moment = now or datetime.now(UTC)
        queued = still_owing = 0
        sent: list[uuid.UUID] = []
        await self._expire_gaps(moment)

        async with self._database.session() as session:
            due = await IndexingSweep(session).claim_due(
                now=moment,
                unenqueued_before=moment - self._grace,
                lease_expired_before=moment - CLAIM_LEASE,
                max_attempts=MAX_INDEXING_ATTEMPTS,
                limit=self._batch_limit,
                requeue_before=moment - self._visibility,
            )
            if not due:
                return IngestionRecoveryOutcome()

            for generation in due:
                try:
                    await self._queue.enqueue(
                        IngestionJob(
                            tenant_id=generation.tenant_id, document_id=generation.document_id
                        )
                    )
                except RedisError:
                    still_owing += 1
                    continue
                queued += 1
                sent.append(generation.generation_id)
            # Stamped in the transaction that holds the rows, so the next pass
            # does not queue them again while the job is still on its way.
            await IndexingSweep(session).mark_enqueued(sent, now=moment)

        outcome = IngestionRecoveryOutcome(
            claimed=len(due),
            queued=queued,
            still_owing=still_owing,
        )
        logger.warning(
            "ingestion_recovery.swept",
            extra={
                "event": "ingestion_recovery.swept",
                "claimed": outcome.claimed,
                "queued": outcome.queued,
                "still_owing": outcome.still_owing,
            },
        )
        return outcome


def unindexed_since(now: datetime, *, grace_seconds: float = GRACE_SECONDS) -> datetime:
    """The cutoff the sweep, the gauge and the operator command all use.

    One function rather than three thresholds, for the reason
    `unprocessed_since` exists: an operator alerted on a backlog and an operator
    running the command must be looking at the same set of documents, and two
    independently chosen numbers would make the alert fire on work the sweep
    considers in flight.
    """
    return now - timedelta(seconds=grace_seconds)


__all__ = [
    "BATCH_LIMIT",
    "GRACE_SECONDS",
    "POLL_SECONDS",
    "IngestionRecoveryOutcome",
    "IngestionRecoveryWorker",
    "unindexed_since",
]
