"""Scheduling a campaign, and pausing or cancelling one that is under way.

Scheduling is where a campaign's cost is committed: its audience is counted against
the plan under the limit's lock, and everything that would stop it is asked first.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Final

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.public import (
    AuditAction,
    AuditActorKind,
    AuditTrail,
)
from app.modules.billing.public import (
    EntitlementService,
    LimitKey,
)
from app.modules.campaigns.models.campaign import (
    Campaign,
    CampaignStatus,
    CampaignStopReason,
)
from app.modules.campaigns.repositories.campaign_repository import (
    CampaignRecipientRepository,
    CampaignRepository,
)
from app.modules.campaigns.services.campaign_eligibility import (
    HEADER_MEDIA_NOT_STORED_CODE,
    CampaignEligibility,
)
from app.modules.campaigns.services.campaign_outcomes import CampaignOutcomes, clear_wait
from app.modules.channels.public import (
    LIMIT_UNKNOWN_CODE,
    MessagingLimitService,
    find_whatsapp_account,
    limit_for_account,
)
from app.modules.identity.public import User
from app.modules.media.public import (
    find_header_file,
)
from app.shared.exceptions import (
    PlanLimitExceededError,
    ValidationError,
)
from app.shared.observability.logging import get_logger
from app.shared.observability.telemetry import (
    record_campaign_stop,
)

logger = get_logger(__name__)

# The stable error code a schedule is refused with when the plan in force does
# not include the campaign's channel (CMP-24): a 402, like every other plan
# refusal, because the answer is an upgrade, not a permission.
CHANNEL_NOT_IN_PLAN_CODE: Final = "channel_not_in_plan"

# The stable error code for a `scheduled_at` without a UTC offset (CMP-15).
NAIVE_SCHEDULE_CODE: Final = "scheduled_at_needs_offset"

# The stable error codes for a deadline without an offset, or not after the
# start (LIM-06).
SEND_UNTIL_NAIVE_CODE: Final = "send_until_needs_offset"

SEND_UNTIL_BEFORE_START_CODE: Final = "send_until_before_start"

# How far ahead a campaign may be scheduled. The lower bound is zero: sending
# now is a legitimate thing to ask for, unlike a follow-up, which exists
# precisely to happen later.
MAX_SCHEDULE_AHEAD: Final = timedelta(days=90)

# Statuses a campaign may be scheduled from. A running one is excluded on
# purpose: rescheduling something already writing to people is not a schedule
# change, it is a pause followed by a decision.
#
# `FAILED` is included, and that is deliberate. A campaign fails because of a
# condition outside itself — a number disabled, a template withdrawn, a missing
# credential — and every one of those is something a workspace fixes and then
# wants to carry on from. Its remaining recipients are still pending and still
# have not been written to, so resuming sends to them and to nobody twice. What
# `FAILED` keeps that `PAUSED` does not is `last_error`: the reason it stopped.
SCHEDULABLE_FROM: Final[frozenset[CampaignStatus]] = frozenset(
    {CampaignStatus.DRAFT, CampaignStatus.PAUSED, CampaignStatus.FAILED},
)

# Statuses from which cancelling changes nothing, because the campaign is
# already over. `FAILED` is deliberately *not* one of them: it is resumable, so
# a workspace that has decided against a broken campaign needs a way to close it
# for good rather than leaving something a later hand could reschedule.
ALREADY_OVER: Final[frozenset[CampaignStatus]] = frozenset(
    {CampaignStatus.COMPLETED, CampaignStatus.CANCELLED},
)


class CampaignLifecycle:
    """Schedules, pauses and cancels one workspace's campaigns."""

    def __init__(
        self,
        *,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        entitlements: EntitlementService | None = None,
        limits: MessagingLimitService | None = None,
    ) -> None:
        self._session = session
        self._tenant_id = tenant_id
        self._entitlements = entitlements
        # Reads Meta's messaging limit before a schedule when the stored value
        # is stale (LIM-01). A request supplies it; the worker never reads.
        self._limits = limits
        self._campaigns = CampaignRepository(session, tenant_id=tenant_id)
        self._recipients = CampaignRecipientRepository(session, tenant_id=tenant_id)
        self._audit = AuditTrail(session, tenant_id=tenant_id)
        self._eligibility = CampaignEligibility(session=session, tenant_id=tenant_id)
        self._outcomes = CampaignOutcomes(session=session, tenant_id=tenant_id)

    async def refresh_messaging_limit(self, campaign_id: uuid.UUID) -> None:
        """Read the sending number's limit again if it is older than the refresh age (LIM-01).

        Called by the schedule route before `schedule`, outside any lock: a
        Graph call is never made under a row or advisory lock (ADR-093). A
        read that fails leaves the stored value in force; one never read
        leaves the schedule to refuse.
        """
        if self._limits is None:
            return
        campaign = await self._campaigns.require_by_id(campaign_id)
        account = await find_whatsapp_account(
            self._session, campaign.account_id, tenant_id=self._tenant_id
        )
        if account is None:
            return
        await self._limits.refresh_if_stale(account)

    async def schedule(
        self,
        *,
        campaign_id: uuid.UUID,
        scheduled_at: datetime | None = None,
        actor: User | None = None,
        send_until: datetime | None = None,
    ) -> Campaign:
        """Hand the campaign to the worker, now or at a moment in the future.

        `None` means now, which is the common case: a person has reviewed the
        audience and wants it to go. The worker still does the sending, so even
        "now" never blocks a request behind ten thousand messages.
        """
        # Locked, and read as it is now (CMP-04): an audience being
        # materialised holds this row until it commits, and is then counted.
        campaign = await self._campaigns.lock_by_id(campaign_id)
        if campaign.status not in SCHEDULABLE_FROM:
            raise ValidationError(f"A {campaign.status.value} campaign cannot be scheduled.")
        # A paused or failed campaign scheduled again is resumed (PG-05).
        resumed = campaign.status is not CampaignStatus.DRAFT

        pending = await self._recipients.pending_count(campaign.id)
        if pending == 0:
            raise ValidationError("This campaign has nobody left to send to.")
        if not (await limit_for_account(self._session, campaign.account_id)).known:
            # **Never against a limit nobody has read** (LIM-01): Meta's
            # messaging limit for this number's portfolio could not be read
            # yet. Refused, and read again at the next attempt.
            raise ValidationError(
                "WhatsApp's messaging limit for this number could not be read yet. "
                "Try again in a moment.",
                error_code=LIMIT_UNKNOWN_CODE,
            )
        if campaign.header_media_id is not None:
            # A header file retention has removed since composition (HM-07):
            # refused here, rather than scheduled to pause at its first batch.
            header_file = await find_header_file(
                self._session, campaign.header_media_id, tenant_id=self._tenant_id
            )
            if header_file is None or not header_file.is_stored:
                raise ValidationError(
                    "This campaign's header file is no longer stored. Compose the campaign "
                    "again with a new one.",
                    error_code=HEADER_MEDIA_NOT_STORED_CODE,
                )

        if self._entitlements is not None:
            # The request's own entitlement service, which carries the
            # deployment's default plan for a workspace on none.
            if not await self._entitlements.channel_in_plan(
                await self._eligibility.channel_of(campaign)
            ):
                # A campaign whose every copy would be skipped as
                # `channel_not_in_plan` is refused here, before it reserves
                # anything (CMP-24, ENT-16). The per-batch check stays: a plan
                # can change after scheduling.
                raise PlanLimitExceededError(
                    "The plan in force does not include this campaign's channel.",
                    error_code=CHANNEL_NOT_IN_PLAN_CODE,
                )
            # Checked for the whole audience at once, before a single message
            # goes out. Refusing halfway through a broadcast would leave a
            # workspace having written to some of its customers and not others,
            # which is worse than refusing it outright (ADR-030).
            # Under the workspace's lock for this allowance, counting what
            # other live campaigns have already been promised (BILL-08) - and
            # **both counts are read after the lock is taken** (CMP-03): they
            # are handed over as coroutine functions, not evaluated here.
            # Evaluated as arguments, the read ran before the lock and two
            # campaigns scheduled together both fitted into one remainder.
            await self._entitlements.reserve_period(
                LimitKey.PERIOD_CAMPAIGN_MESSAGES,
                additional=lambda: self._recipients.pending_count(campaign.id),
                reserved=lambda: self._recipients.pending_in_other_live_campaigns(campaign.id),
            )

        if scheduled_at is not None and scheduled_at.utcoffset() is None:
            # Refused rather than taken as UTC (CMP-15): a Cairo admin's 10:00
            # was sent at 13:00 local. The workspace has a zone (TZ-01), but a
            # wall time on a DST change day can name two instants or none, so
            # the client resolves it first - `GET /workspace/local-time` does
            # (TZ-08) - and sends the instant with its offset.
            raise ValidationError(
                "A scheduled time needs a UTC offset, for example 2026-10-20T10:00:00+03:00.",
                error_code=NAIVE_SCHEDULE_CODE,
            )
        now = datetime.now(UTC)
        when = now if scheduled_at is None else scheduled_at
        if when - now > MAX_SCHEDULE_AHEAD:
            raise ValidationError(
                f"A campaign cannot be scheduled more than {MAX_SCHEDULE_AHEAD.days} days ahead."
            )
        if send_until is not None:
            # A deadline, like a start, is an instant: it needs its offset, and
            # it comes after the start it ends (LIM-06).
            if send_until.utcoffset() is None:
                raise ValidationError(
                    "A deadline needs a UTC offset, for example 2026-10-23T23:59:00+03:00.",
                    error_code=SEND_UNTIL_NAIVE_CODE,
                )
            if send_until <= max(when, now):
                raise ValidationError(
                    "The deadline must come after the campaign starts.",
                    error_code=SEND_UNTIL_BEFORE_START_CODE,
                )

        campaign.status = CampaignStatus.SCHEDULED
        campaign.scheduled_at = max(when, now)
        campaign.send_until = send_until
        campaign.next_send_at = None
        # A fresh schedule is owned by nobody until a sweep claims it.
        campaign.lease_token = None
        campaign.last_error = None
        campaign.status_reason = None
        clear_wait(campaign)
        # Writing to thousands of people who did not just say something is the
        # single most consequential thing a workspace can do here, so who
        # authorised it and how many it would reach are both recorded.
        self._audit.record(
            AuditAction.CAMPAIGN_SCHEDULED,
            actor=actor,
            target_type="campaign",
            target_id=campaign.id,
            target_label=campaign.name,
            meta={
                "recipients": pending,
                "scheduled_at": campaign.scheduled_at.isoformat(),
                "send_until": send_until.isoformat() if send_until is not None else None,
                "resumed": resumed,
            },
        )
        logger.info(
            "campaign.scheduled",
            extra={
                "campaign_id": str(campaign.id),
                "scheduled_at": campaign.scheduled_at.isoformat(),
                "pending": pending,
            },
        )
        return campaign

    async def pause(self, campaign_id: uuid.UUID, *, actor: User | None = None) -> Campaign:
        """Stop sending, keep the rest of the list.

        Reversible, which is the whole point: somebody watching a campaign go
        out and having second thoughts needs an action that is not destructive.
        It stops at the next recipient, not after the batch in flight (CMP-08):
        the worker re-reads the campaign before every person.
        """
        campaign = await self._campaigns.require_by_id(campaign_id)
        if campaign.is_finished:
            raise ValidationError(f"A {campaign.status.value} campaign cannot be paused.")
        if campaign.status is CampaignStatus.DRAFT:
            raise ValidationError("A draft is not sending.")

        campaign.status = CampaignStatus.PAUSED
        campaign.status_reason = CampaignStopReason.ADMIN_PAUSED.value
        clear_wait(campaign)
        # Audited like scheduling and cancelling (CMP-14): stopping a
        # broadcast part-way is a decision somebody is answerable for.
        self._audit.record(
            AuditAction.CAMPAIGN_PAUSED,
            actor=actor,
            target_type="campaign",
            target_id=campaign.id,
            target_label=campaign.name,
            meta={"reason": CampaignStopReason.ADMIN_PAUSED.value},
        )
        logger.info("campaign.paused", extra={"campaign_id": str(campaign.id)})
        await record_campaign_stop(CampaignStopReason.ADMIN_PAUSED.value)
        return campaign

    async def pause_unserved_campaigns(
        self,
        *,
        reason: CampaignStopReason,
        actor: User | None = None,
        actor_kind: AuditActorKind | None = None,
    ) -> int:
        """Pause every scheduled or running campaign of a workspace leaving service.

        Called in the transaction that suspends or deletes the workspace, or
        suspends its subscription (CMP-02, CMQ-11). The worker's own gate,
        asked before every batch and every recipient, is the authoritative
        guard; this is what makes the stop visible as a state with a reason,
        so nobody looking at a suspended workspace sees campaigns waiting to
        go out against its customers.

        **Paused, not failed or cancelled, and never resumed by itself.** A
        restored workspace or a settled invoice leaves these campaigns paused;
        an admin reschedules them, and the reservation is taken again then, in
        the period they will run in. A broadcast arriving weeks later because a
        suspension was lifted is not something anybody decided.
        """
        campaigns = await self._campaigns.lock_live()
        for campaign in campaigns:
            self._outcomes.pause_for(campaign, reason)
            self._audit.record(
                AuditAction.CAMPAIGN_PAUSED,
                actor=actor,
                actor_kind=actor_kind,
                target_type="campaign",
                target_id=campaign.id,
                target_label=campaign.name,
                meta={"reason": reason.value},
            )
            await record_campaign_stop(reason.value)
        if campaigns:
            logger.info(
                "campaign.paused_on_workspace_change",
                extra={
                    "event": "campaign.paused_on_workspace_change",
                    "tenant_id": str(self._tenant_id),
                    "reason": reason.value,
                    "paused": len(campaigns),
                },
            )
        return len(campaigns)

    async def cancel(self, campaign_id: uuid.UUID, *, actor: User | None = None) -> Campaign:
        """Finish the campaign where it stands. What was sent stays sent.

        A failed campaign can be cancelled, unlike a completed or an already
        cancelled one. Failure is recoverable — the campaign can be rescheduled
        once its cause is fixed — so a workspace that has decided against it
        needs this to be the way it says so.
        """
        campaign = await self._campaigns.require_by_id(campaign_id)
        if campaign.status in ALREADY_OVER:
            return campaign

        campaign.status = CampaignStatus.CANCELLED
        campaign.cancelled_at = datetime.now(UTC)
        clear_wait(campaign)
        self._audit.record(
            AuditAction.CAMPAIGN_CANCELLED,
            actor=actor,
            target_type="campaign",
            target_id=campaign.id,
            target_label=campaign.name,
        )
        logger.info("campaign.cancelled", extra={"campaign_id": str(campaign.id)})
        return campaign


__all__ = [
    "ALREADY_OVER",
    "CHANNEL_NOT_IN_PLAN_CODE",
    "MAX_SCHEDULE_AHEAD",
    "NAIVE_SCHEDULE_CODE",
    "SCHEDULABLE_FROM",
    "SEND_UNTIL_BEFORE_START_CODE",
    "SEND_UNTIL_NAIVE_CODE",
    "CampaignLifecycle",
]
