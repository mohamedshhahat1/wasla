"""The worker that removes stored files once they are old enough.

Time-triggered, so it polls PostgreSQL rather than blocking on a queue, in the
same shape as the follow-up, campaign and billing loops (ADR-022): a file
becoming eligible is a row whose date has arrived, not a message somebody
pushed.

It sweeps far less often than any of them - daily, by default. Retention is
measured in days, and a file that becomes eligible at 02:00 and is removed at
11:00 has cost nobody anything.

**Not a queue job, and that is the decision.** Enqueueing one job per file would
put the deletion of customer data behind the replay command, where an operator
could re-run a dead-lettered purge weeks later against a row that has since been
re-populated. The claim in the database is a better record of intent than a job
payload, it survives Redis entirely, and resuming after a crash is a query rather
than a recovery mechanism - which is the same reason the billing sweep is not a
queue either.

A deployment that has not set `MEDIA_RETENTION_DAYS` runs this loop and it does
nothing: `claim` returns immediately on a retention of zero. That is deliberate
over not starting the loop at all, because the reconciliation pass below still
has to run - a deployment that turns retention *off* after a failed sweep would
otherwise strand every row that sweep had claimed.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Final

from app.modules.campaigns.repositories.campaign_repository import prune_create_keys
from app.modules.campaigns.services.campaign_composition import CREATE_KEY_LIFETIME
from app.modules.channels.repositories.whatsapp_repository import WebhookPayloadRetention
from app.modules.channels.services.business_initiated_ledger import BusinessInitiatedLedger
from app.modules.media.services.media_retention_service import (
    MediaRetentionService,
    RetentionOutcome,
)
from app.shared.config.settings import Settings
from app.shared.database.session import Database
from app.shared.observability.logging import get_logger
from app.shared.observability.telemetry import (
    record_retention_pass,
    record_webhook_payload_retention,
)
from app.shared.storage.storage import MediaStorage, build_media_storage

logger = get_logger(__name__)

# Daily. A retention period is a date, and sweeping harder would be querying
# constantly to learn nothing.
POLL_SECONDS: Final = 86_400.0
# How long a business-initiated ledger row is kept (LIM-03): twice the window
# the reservation reads.
LEDGER_RETENTION: Final = timedelta(hours=48)


class RetentionWorker:
    """Polls for stored files past their retention and removes them."""

    def __init__(
        self,
        *,
        database: Database,
        settings: Settings,
        storage: MediaStorage | None = None,
        poll_seconds: float | None = None,
    ) -> None:
        self._database = database
        self._settings = settings
        # Built from the same factory the API and the media worker use, so a
        # deployment cannot sweep one store while writing to another - which
        # would delete nothing and report success.
        self._storage = storage or build_media_storage(settings)
        self._poll_seconds = (
            poll_seconds if poll_seconds is not None else settings.media_retention_poll_seconds
        )
        self._running = False
        # Set by stop(), so shutdown does not wait out a day.
        self._stopping = asyncio.Event()

    async def run_forever(self) -> None:
        """Sweep until asked to stop."""
        self._running = True
        self._stopping.clear()
        logger.info(
            "retention.worker_started",
            extra={"retention_days": self._settings.media_retention_days},
        )
        while self._running:
            try:
                await self.run_once()
            except Exception:
                # A failed sweep must not kill the loop. The store being
                # unavailable for a day is not a reason to stop trying, and the
                # claimed rows are still claimed when it comes back.
                logger.exception("retention.sweep_failed")
            try:
                # Independent of the media store: raw payloads age out even
                # while a store is refusing deletions (DB-011).
                await self.redact_webhook_payloads()
            except Exception:
                logger.exception("retention.webhook_redaction_failed")
            try:
                # The business-initiated ledger is only ever read 24 hours
                # back (LIM-03); its rows go after 48.
                await self.prune_business_initiated_ledger()
            except Exception:
                logger.exception("retention.ledger_prune_failed")
            try:
                # A campaign create key names its draft for a day (PG-08).
                await self.prune_campaign_create_keys()
            except Exception:
                logger.exception("retention.create_key_prune_failed")
            try:
                await asyncio.wait_for(self._stopping.wait(), timeout=self._poll_seconds)
            except TimeoutError:
                continue
        logger.info("retention.worker_stopped")

    def stop(self) -> None:
        self._running = False
        self._stopping.set()

    async def run_once(self, *, now: datetime | None = None) -> RetentionOutcome:
        """One pass. Returns what it did.

        Reconciliation runs first. A row an earlier pass claimed and could not
        finish is work that is already decided, and finishing it before claiming
        anything new keeps a store that is refusing deletions from accumulating
        an ever-growing set of half-done rows behind an ever-growing set of new
        claims.
        """
        moment = now or datetime.now(UTC)
        batch = self._settings.media_retention_batch_size

        async with self._database.session() as session:
            service = MediaRetentionService(session=session, storage=self._storage)

            resumed = await service.reconcile(limit=batch)
            outcome = await service.sweep(
                now=moment,
                retention_days=self._settings.media_retention_days,
                limit=batch,
            )
            pending = await service.pending_count()

        await record_retention_pass(
            purged=outcome.purged + resumed,
            failed=outcome.failed,
            pending=pending,
        )

        if outcome.claimed or resumed:
            logger.info(
                "retention.sweep_completed",
                extra={
                    "event": "retention.sweep_completed",
                    "claimed": outcome.claimed,
                    "purged": outcome.purged,
                    "resumed": resumed,
                    "failed": outcome.failed,
                    "pending": pending,
                },
            )
        return outcome

    async def prune_business_initiated_ledger(self, *, now: datetime | None = None) -> int:
        """Delete business-initiated ledger rows older than 48 hours (LIM-03).

        The reservation counts the last 24 hours and nothing older, so a row
        past 48 is never read again: it is a record of a phone number with no
        purpose left. One statement, in a short transaction of its own.
        """
        moment = now or datetime.now(UTC)
        async with self._database.session() as session:
            pruned = await BusinessInitiatedLedger(
                session, share=self._settings.campaign_portfolio_limit_share
            ).prune(before=moment - LEDGER_RETENTION)
        if pruned:
            logger.info(
                "retention.ledger_pruned",
                extra={"event": "retention.ledger_pruned", "pruned": pruned},
            )
        return pruned

    async def prune_campaign_create_keys(self, *, now: datetime | None = None) -> int:
        """Delete campaign create keys older than a day (PG-08).

        A key is honoured for 24 hours and forgotten by the next create that
        reuses it; this removes the ones nobody reuses.
        """
        moment = now or datetime.now(UTC)
        async with self._database.session() as session:
            pruned = await prune_create_keys(session, before=moment - CREATE_KEY_LIFETIME)
        if pruned:
            logger.info(
                "retention.create_keys_pruned",
                extra={"event": "retention.create_keys_pruned", "pruned": pruned},
            )
        return pruned

    async def redact_webhook_payloads(self, *, now: datetime | None = None) -> int:
        """Clear processed webhook payloads past their window (DB-011).

        One short transaction per batch, until a batch comes back short, so a
        large first run never becomes one long transaction.
        """
        moment = now or datetime.now(UTC)
        days = self._settings.whatsapp_event_payload_retention_days
        cutoff = moment - timedelta(days=days)
        batch = self._settings.whatsapp_event_redaction_batch_size
        redacted = 0
        while True:
            async with self._database.session() as session:
                cleared = await WebhookPayloadRetention(session).redact(
                    older_than=cutoff, now=moment, limit=batch
                )
            redacted += cleared
            if cleared < batch:
                break
        async with self._database.session() as session:
            pending = await WebhookPayloadRetention(session).pending(older_than=cutoff)
        await record_webhook_payload_retention(redacted=redacted, pending=pending)
        if redacted:
            logger.info(
                "retention.webhook_payloads_redacted",
                extra={
                    "event": "retention.webhook_payloads_redacted",
                    "redacted": redacted,
                    "pending": pending,
                },
            )
        return redacted
