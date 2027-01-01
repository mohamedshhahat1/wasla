"""What stopping, waiting, finishing and failing do to a campaign and its recipients.

Every way a campaign or one person in it ends is written here, and every refusal is
recorded rather than raised past the point where it can be seen.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.public import (
    AuditAction,
    AuditActorKind,
    AuditTrail,
)
from app.modules.campaigns.models.campaign import (
    MAX_ERROR_LENGTH,
    Campaign,
    CampaignRecipient,
    CampaignStatus,
    CampaignStopReason,
    CampaignWaitReason,
    RecipientReason,
    RecipientStatus,
)
from app.modules.campaigns.repositories.campaign_repository import (
    CampaignRecipientRepository,
    CampaignRepository,
)
from app.shared.observability.logging import get_logger
from app.shared.observability.telemetry import (
    record_campaign_event,
    record_campaign_stop,
    record_campaign_wait,
)

logger = get_logger(__name__)

_DEADLINE_PASSED: Final = "The campaign's deadline passed before this person was sent."


@dataclass(frozen=True, slots=True)
class BatchOutcome:
    """What one sweep of one campaign did."""

    campaign_id: uuid.UUID
    status: CampaignStatus
    sent: int = 0
    failed: int = 0
    skipped: int = 0

    @property
    def attempted(self) -> int:
        return self.sent + self.failed + self.skipped


def clear_wait(campaign: Campaign) -> None:
    """A campaign that sends, or leaves the live statuses, is not waiting for anything."""
    campaign.waiting_reason = None
    campaign.resumes_at = None


class CampaignOutcomes:
    """Writes how campaigns of one workspace, and people in them, end."""

    def __init__(
        self,
        *,
        session: AsyncSession,
        tenant_id: uuid.UUID,
    ) -> None:
        self._campaigns = CampaignRepository(session, tenant_id=tenant_id)
        self._recipients = CampaignRecipientRepository(session, tenant_id=tenant_id)
        self._audit = AuditTrail(session, tenant_id=tenant_id)

    async def pause_unserved(
        self,
        campaign: Campaign,
        reason: CampaignStopReason,
        *,
        sent: int = 0,
        failed: int = 0,
        skipped: int = 0,
    ) -> BatchOutcome:
        """Pause a campaign the worker found unserved, and say so in the audit log."""
        self.pause_for(campaign, reason)
        self._audit.record(
            AuditAction.CAMPAIGN_PAUSED,
            actor=None,
            actor_kind=AuditActorKind.SYSTEM,
            target_type="campaign",
            target_id=campaign.id,
            target_label=campaign.name,
            meta={"reason": reason.value},
        )
        await record_campaign_stop(reason.value)
        logger.warning(
            "campaign.paused_unserved",
            extra={
                "event": "campaign.paused_unserved",
                "campaign_id": str(campaign.id),
                "reason": reason.value,
            },
        )
        return BatchOutcome(
            campaign.id, CampaignStatus.PAUSED, sent=sent, failed=failed, skipped=skipped
        )

    @staticmethod
    def pause_for(campaign: Campaign, reason: CampaignStopReason) -> None:
        campaign.status = CampaignStatus.PAUSED
        campaign.status_reason = reason.value
        campaign.next_send_at = None
        campaign.lease_token = None
        clear_wait(campaign)

    async def wait(
        self,
        campaign: Campaign,
        reason: CampaignWaitReason,
        *,
        until: datetime,
        sent: int = 0,
        failed: int = 0,
        skipped: int = 0,
    ) -> BatchOutcome:
        """End the batch without sending, and come back at `until` (TZ-03, LIM-04, FREQ-01).

        **A wait is not a pause.** The status stays `scheduled` or `running`,
        no recipient's state or attempts change, the lease is given up - a
        waiting campaign is nobody's - and `next_send_at` is the moment it is
        due again, which is how the rate limit has always been stored (ADR-026):
        a timestamp, never a sleep. Recorded once per transition into a wait -
        an audit entry by the system and `wasla_campaign_waits_total` - never
        once per batch.
        """
        entering = campaign.waiting_reason != reason.value
        campaign.waiting_reason = reason.value
        campaign.resumes_at = until
        campaign.next_send_at = until
        if campaign.send_until is not None and campaign.send_until < until:
            # Woken at the deadline to close, not after it (LIM-06).
            campaign.next_send_at = campaign.send_until
        campaign.lease_token = None
        campaign.consecutive_batch_failures = 0
        if entering:
            self._audit.record(
                AuditAction.CAMPAIGN_WAITING,
                actor=None,
                actor_kind=AuditActorKind.SYSTEM,
                target_type="campaign",
                target_id=campaign.id,
                target_label=campaign.name,
                meta={"reason": reason.value, "resumes_at": until.isoformat()},
            )
            await record_campaign_wait(reason.value)
            logger.info(
                "campaign.waiting",
                extra={
                    "event": "campaign.waiting",
                    "campaign_id": str(campaign.id),
                    "reason": reason.value,
                    "resumes_at": until.isoformat(),
                },
            )
        return BatchOutcome(campaign.id, campaign.status, sent=sent, failed=failed, skipped=skipped)

    def skip(
        self, recipient: CampaignRecipient, detail: str, reason: RecipientReason
    ) -> RecipientStatus:
        """A policy outcome, never retried: the reason will not change by itself."""
        recipient.status = RecipientStatus.SKIPPED
        recipient.last_error = detail[:MAX_ERROR_LENGTH]
        recipient.reason_code = reason.value
        return RecipientStatus.SKIPPED

    def abandon_recipient(self, recipient: CampaignRecipient, detail: str) -> RecipientStatus:
        """A send whose outcome nobody can determine. Terminal, never retried.

        Kept apart from `fail_recipient`, which is for attempts that provably
        delivered nothing and are worth another go, and from `skip`, which is a
        policy refusal. This one records that a message may already be on
        somebody's phone - `recipient.message_id` names it - and that no second
        one was sent (ADR-093).
        """
        recipient.attempts += 1
        recipient.status = RecipientStatus.FAILED
        recipient.last_error = detail[:MAX_ERROR_LENGTH]
        recipient.reason_code = RecipientReason.DELIVERY_UNCONFIRMED.value
        return RecipientStatus.FAILED

    def fail_recipient(self, recipient: CampaignRecipient, detail: str) -> RecipientStatus:
        """An attempt that broke. Retried until the attempts run out."""
        recipient.attempts += 1
        recipient.last_error = detail[:MAX_ERROR_LENGTH]
        # The message this attempt staged, if it staged one, is a finished
        # undelivered send. Unlinking it keeps the invariant `_deliver` reads: a
        # pending recipient naming a message is one whose send nobody resolved.
        recipient.message_id = None
        if recipient.is_exhausted:
            recipient.status = RecipientStatus.FAILED
            recipient.reason_code = RecipientReason.ATTEMPTS_EXHAUSTED.value
            return RecipientStatus.FAILED
        # Left pending, so the next batch picks it up. No backoff of its own:
        # the campaign's own rate limit already spaces the attempts out.
        return RecipientStatus.PENDING

    async def stopped(
        self, campaign: Campaign, *, sent: int, failed: int, skipped: int
    ) -> BatchOutcome:
        """A batch that ended because the campaign is no longer this worker's to send.

        Nothing is written to the campaign: whoever paused, cancelled or took
        it over owns its state now. The recipients this batch already settled
        are flushed with the session as usual.
        """
        status = await self._campaigns.current_status(campaign.id)
        logger.info(
            "campaign.batch_stopped",
            extra={
                "event": "campaign.batch_stopped",
                "campaign_id": str(campaign.id),
                "status": status.value if status is not None else None,
                "sent": sent,
            },
        )
        if status in (CampaignStatus.SCHEDULED, CampaignStatus.RUNNING):
            # Still live, so the claim itself was lost (CMP-01).
            await record_campaign_event("lease_lost")
        return BatchOutcome(
            campaign_id=campaign.id,
            status=status or campaign.status,
            sent=sent,
            failed=failed,
            skipped=skipped,
        )

    async def close_at_deadline(self, campaign: Campaign, now: datetime) -> BatchOutcome:
        """Skip everybody still pending and complete the campaign (LIM-06)."""
        skipped = await self._recipients.skip_pending(
            campaign.id,
            reason=RecipientReason.SEND_WINDOW_CLOSED.value,
            detail=_DEADLINE_PASSED,
        )
        logger.info(
            "campaign.deadline_passed",
            extra={
                "event": "campaign.deadline_passed",
                "campaign_id": str(campaign.id),
                "skipped": skipped,
            },
        )
        outcome = self.complete(campaign, now)
        return BatchOutcome(campaign.id, outcome.status, skipped=skipped)

    def complete(self, campaign: Campaign, now: datetime) -> BatchOutcome:
        campaign.status = CampaignStatus.COMPLETED
        campaign.completed_at = now
        campaign.next_send_at = None
        campaign.lease_token = None
        clear_wait(campaign)
        # The system's own end of a campaign, once (PG-05).
        self._audit.record(
            AuditAction.CAMPAIGN_COMPLETED,
            target_type="campaign",
            target_id=campaign.id,
            target_label=campaign.name,
        )
        logger.info("campaign.completed", extra={"campaign_id": str(campaign.id)})
        return BatchOutcome(campaign.id, CampaignStatus.COMPLETED)

    async def fail(
        self, campaign: Campaign, detail: str, *, reason: CampaignStopReason
    ) -> BatchOutcome:
        campaign.status = CampaignStatus.FAILED
        campaign.last_error = detail[:MAX_ERROR_LENGTH]
        campaign.status_reason = reason.value
        campaign.next_send_at = None
        campaign.lease_token = None
        clear_wait(campaign)
        self._audit.record(
            AuditAction.CAMPAIGN_FAILED,
            target_type="campaign",
            target_id=campaign.id,
            target_label=campaign.name,
            meta={"reason": reason.value},
        )
        logger.warning(
            "campaign.blocked",
            extra={"campaign_id": str(campaign.id), "detail": detail, "reason": reason.value},
        )
        await record_campaign_stop(reason.value)
        return BatchOutcome(campaign.id, CampaignStatus.FAILED)


__all__ = [
    "BatchOutcome",
    "CampaignOutcomes",
    "clear_wait",
]
