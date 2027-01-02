"""Sending the next batch of a campaign, for the worker that holds its lease.

The order here is the guarantee that nobody is written to twice: the campaign is
held, the recipient is taken, the send intent is committed by `MessagingService`
and only then is Meta asked (ADR-093, ADR-134).

**Never someone who asked to stop.** Opt-out is part of the base population, not
a filter a caller can omit, and it is checked again at send time — a person who
opts out while a campaign is running must not receive the rest of it.

**Never faster than the number can bear.** The rate limit is stored on the row
and advanced as batches go out, so a worker that dies does not hand its
successor permission to send a burst.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from time import perf_counter
from typing import Final, TypedDict

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.billing.public import (
    CHANNEL_NOT_IN_PLAN_DETAIL,
)
from app.modules.campaigns.models.campaign import (
    MAX_ERROR_LENGTH,
    Campaign,
    CampaignRecipient,
    CampaignStatus,
    CampaignStopReason,
    CampaignWaitReason,
    HeaderMediaMode,
    RecipientReason,
    RecipientStatus,
)
from app.modules.campaigns.repositories.campaign_repository import (
    DEFAULT_RECIPIENT_BATCH,
    CampaignRecipientRepository,
    CampaignRepository,
)
from app.modules.campaigns.rules.personalisation import (
    Rendered,
)
from app.modules.campaigns.services.campaign_eligibility import CampaignEligibility
from app.modules.campaigns.services.campaign_header_upload import (
    DEFAULT_HEADER_UPLOADS_PER_MINUTE,
    DEFAULT_PROVIDER_UNREACHABLE_PAUSE,
    PROVIDER_UNREACHABLE_BACKOFF,
    CampaignHeaderUpload,
    HeaderState,
)
from app.modules.campaigns.services.campaign_outcomes import (
    BatchOutcome,
    CampaignOutcomes,
    clear_wait,
)
from app.modules.campaigns.services.campaign_rendering import personal
from app.modules.channels.contracts import MessageOrigin, MessageStatus
from app.modules.channels.gateway.outcomes import (
    ProviderAuthError,
    ProviderConnectionRefusedError,
    ProviderUnreachableError,
)
from app.modules.channels.gateway.registry import PAUSED_RECHECK, ChannelPausedError
from app.modules.channels.gateway.throughput import ConnectionThrottledError
from app.modules.channels.public import (
    FILE_HEADER_FORMATS,
    MARKETING_OPTED_OUT_CODE,
    PAIR_RATE_LIMIT_CODE,
    TEMPLATE_PARAMETER_CODES,
    TEMPLATE_WITHDRAWN_CODES,
    CampaignParameters,
    HeaderFileParameter,
    MessagingLimitUnknownError,
    PortfolioLimitReachedError,
    limit_for_account,
    parameter_spec,
    require_template,
    send_components,
)
from app.modules.contacts.public import (
    Contact,
    ContactFrequencyCapError,
    accepts_marketing,
    find_contact,
    push_contact_cap,
)
from app.modules.conversations.public import (
    Conversation,
    Message,
    MessageDeliveryState,
    MessagingService,
    TemplateRefusedError,
    find_conversation,
    message_delivery_state,
    open_conversation,
)
from app.modules.usage.public import UsageEventType, UsageRecorder
from app.modules.workspaces.public import QuietHours
from app.shared.exceptions import (
    DependencyUnavailableError,
    ExternalServiceError,
    RateLimitedError,
    ValidationError,
)
from app.shared.observability.logging import get_logger
from app.shared.observability.telemetry import (
    record_campaign_event,
    record_campaign_send,
)
from app.shared.storage.storage import MediaStorage

logger = get_logger(__name__)

#: Refusals of one file's upload before its recipients are skipped (HMR-02).
HEADER_FILE_REFUSALS_BEFORE_SKIP: Final = 3

# Meta's codes that are final for one person and say nothing about anybody
# else (CMP-06): 131049, the per-user marketing limit ("wait at least 24 hours
# before resending ... will only result in another error"), and 131026, a
# message undeliverable to this person. Error-codes page, read 2026-10-13
# (EXT-CMP-03). Re-asking within the campaign is never worth an attempt.
TERMINAL_PER_PERSON_CODES: Final[dict[int, str]] = {
    131049: RecipientReason.MARKETING_LIMIT_PER_USER.value,
    131026: RecipientReason.UNDELIVERABLE.value,
}

# How long a person deferred by Meta's pair rate limit (131056) waits before
# the campaign asks again. Meta gives no figure beyond "wait and retry"; the
# pair limit is about one message every few seconds, so a minute is generous
# and costs the rest of the audience nothing (CMP-18).
PAIR_RATE_LIMIT_DEFERRAL: Final = timedelta(minutes=1)

# Meta's "Unable to upload the media used in the message" (Error codes, read
# 2026-10-15): the only code it documents for a send that could not use its
# media. It names none for an expired id; this is the one acted on (HM-06).
HEADER_MEDIA_REJECTED_CODE: Final = 131053

# One marketing message per contact per 24 hours (FREQ-01), and the margin a
# capped person waits beyond their moment, so they are never asked a second early.
DEFAULT_CONTACT_CAP_INTERVAL: Final = timedelta(hours=24)

CONTACT_CAP_MARGIN: Final = timedelta(minutes=5)

# Meta's per-user marketing limit (131049).
MARKETING_LIMIT_PER_USER_CODE: Final = 131049

# How often a campaign whose number's messaging limit was never read looks
# again (LIM-01). The deploy step reads every connection's limit; this is what
# a campaign does until it has.
LIMIT_UNKNOWN_RECHECK: Final = timedelta(minutes=5)

_CONTACT_CAPPED: Final = (
    "This customer was sent a marketing message in the last 24 hours, "
    "and the campaign's deadline came first."
)


@dataclass(frozen=True, slots=True)
class CampaignLease:
    """The claim a worker holds on one campaign while it sends a batch (CMP-01, ADR-134).

    `token` is what `claim_due` wrote on the row; `duration` is how long each
    renewal extends it. Renewed before every recipient, so it has to outlast
    one send - not a batch, and not a sweep of five batches.
    """

    token: uuid.UUID
    duration: timedelta


class _Deferred:
    """A recipient deferred by a per-person limit: neither sent nor failed (CMP-18)."""


def _send_outcome(recipient: CampaignRecipient, outcome: RecipientStatus) -> str:
    """The `wasla_campaign_sends_total` outcome of one recipient's send."""
    if recipient.reason_code == RecipientReason.DELIVERY_UNCONFIRMED.value:
        return "abandoned"
    return {
        RecipientStatus.SENT: "sent",
        RecipientStatus.SKIPPED: "skipped",
    }.get(outcome, "failed")


class _CampaignWideRefusalError(Exception):
    """A refusal that is about the campaign's template, raised out of one recipient's send.

    `dispatch_batch` fails the campaign once with its reason, rather than
    letting every remaining recipient discover it (CMP-05, CMP-19).
    """

    def __init__(self, reason: CampaignStopReason, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


class _HeaderFileRejectedError(Exception):
    """Meta refused a send for the header file it carried (131053, HM-06)."""


class _BatchEndedError(Exception):
    """The batch is over because of the header file; `outcome` says how."""

    def __init__(self, outcome: BatchOutcome) -> None:
        super().__init__(outcome.status.value)
        self.outcome = outcome


class _Counted(TypedDict):
    """What a batch did so far, as the outcomes take it."""

    sent: int
    failed: int
    skipped: int


_DEFERRED: Final = _Deferred()


@dataclass(slots=True)
class _Batch:
    """One batch while it is being sent: what its steps share, and what they did so far."""

    campaign: Campaign
    moment: datetime
    lease: CampaignLease | None
    started: float = field(default_factory=perf_counter)
    claimed: list[CampaignRecipient] = field(default_factory=list)
    header: HeaderState = field(default_factory=HeaderState)
    sent: int = 0
    failed: int = 0
    skipped: int = 0
    deferred: int = 0
    #: Meta answered for somebody, whatever it answered.
    reached_provider: bool = False
    #: The batch stops here, and the campaign comes back then.
    throttled_until: datetime | None = None

    def clock(self) -> datetime:
        """The sweep's own clock, advanced by the time this batch has taken.

        A test's `now` stays meaningful, and a long batch does not date its lease
        renewals and its pacing from when it began.
        """
        return self.moment + timedelta(seconds=perf_counter() - self.started)

    def lease_until(self) -> datetime | None:
        return self.clock() + self.lease.duration if self.lease is not None else None

    @property
    def token(self) -> uuid.UUID | None:
        return self.lease.token if self.lease is not None else None

    @property
    def counted(self) -> _Counted:
        return {"sent": self.sent, "failed": self.failed, "skipped": self.skipped}


class CampaignSending:
    """Sends one workspace's campaigns, batch by batch."""

    def __init__(
        self,
        *,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        messaging: MessagingService | None = None,
        default_plan_code: str | None = None,
        provider_unreachable_pause: timedelta | None = None,
        storage: MediaStorage | None = None,
        header_media_refresh: timedelta | None = None,
        header_uploads_per_minute: int = DEFAULT_HEADER_UPLOADS_PER_MINUTE,
        contact_cap_interval: timedelta | None = None,
    ) -> None:
        self._session = session
        self._tenant_id = tenant_id
        self._messaging = messaging
        # How long Meta may stay unreachable before a waiting campaign is
        # paused for a person to look at (CMP-07).
        self._provider_unreachable_pause = (
            provider_unreachable_pause
            if provider_unreachable_pause is not None
            else DEFAULT_PROVIDER_UNREACHABLE_PAUSE
        )
        # One marketing message per contact per this long (FREQ-01).
        self._cap_interval = contact_cap_interval or DEFAULT_CONTACT_CAP_INTERVAL
        self._campaigns = CampaignRepository(session, tenant_id=tenant_id)
        self._recipients = CampaignRecipientRepository(session, tenant_id=tenant_id)
        self._usage = UsageRecorder(session, tenant_id=tenant_id)
        self._eligibility = CampaignEligibility(
            session=session, tenant_id=tenant_id, default_plan_code=default_plan_code
        )
        self._outcomes = CampaignOutcomes(session=session, tenant_id=tenant_id)
        self._header_upload = CampaignHeaderUpload(
            session=session,
            tenant_id=tenant_id,
            provider_unreachable_pause=provider_unreachable_pause,
            storage=storage,
            header_media_refresh=header_media_refresh,
            header_uploads_per_minute=header_uploads_per_minute,
        )

    async def dispatch_batch(
        self,
        campaign: Campaign,
        *,
        now: datetime | None = None,
        batch_limit: int = DEFAULT_RECIPIENT_BATCH,
        lease: CampaignLease | None = None,
    ) -> BatchOutcome:
        """Send the next batch of one campaign, then set when it may send again.

        The worker calls this and does nothing else. Every compliance question
        is re-asked here rather than trusted from composition time, because a
        campaign scheduled last night is a campaign whose number may have been
        disabled and whose template may have been paused since.

        **Ownership is re-established for every recipient** (CMP-01, ADR-134).
        The batch's row locks end at the first send commit (ADR-093 TX1), so
        before each person this asks two things in two single statements: is
        the campaign still live and still this worker's (`hold`, which also
        renews the lease), and is this recipient still pending and nobody
        else's (`take`, which locks it and re-reads it). Either answering no
        means this worker sends nothing for that person. `lease` is the
        worker's claim; without one - a caller driving a single batch - the
        liveness check still runs and only the token is not compared.
        """
        batch = _Batch(campaign, moment=now or datetime.now(UTC), lease=lease)
        ended = await self._may_not_send(batch)
        if ended is not None:
            return ended
        messaging = self._messaging
        if messaging is None:
            raise RuntimeError("CampaignSending needs a messaging service to send.")
        quiet = await self._eligibility.quiet_hours()
        waiting = await self._must_wait(batch, quiet)
        if waiting is not None:
            return waiting

        if campaign.status is CampaignStatus.SCHEDULED:
            campaign.status = CampaignStatus.RUNNING
            campaign.started_at = campaign.started_at or batch.moment

        allowance = max(1, min(batch_limit, campaign.messages_per_minute))
        batch.claimed = await self._recipients.claim_pending(
            campaign.id, limit=allowance, now=batch.moment
        )
        if not batch.claimed:
            return await self._nobody_to_claim(batch)
        ended = await self._prepare_header(batch, messaging)
        if ended is not None:
            return ended

        # Asked once per batch: the plan in force does not change per person.
        in_plan = await self._eligibility.channel_in_plan(campaign)
        for recipient in batch.claimed:
            ended = await self._ended_before(batch, quiet)
            if ended is not None:
                return ended
            if await self._recipients.take(recipient) is None:
                # Another worker owns this person right now, or finished them
                # since the batch was claimed (CMP-01). Not this worker's to
                # send, and no attempt is spent.
                logger.info(
                    "campaign.recipient_owned_elsewhere",
                    extra={
                        "event": "campaign.recipient_owned_elsewhere",
                        "campaign_id": str(campaign.id),
                    },
                )
                await record_campaign_event("recipient_owned_elsewhere")
                continue
            if not in_plan:
                # ENT-16: a channel the plan in force does not include sends
                # nothing automated. A policy outcome, never retried.
                self._outcomes.skip(
                    recipient, CHANNEL_NOT_IN_PLAN_DETAIL, RecipientReason.CHANNEL_NOT_IN_PLAN
                )
                batch.skipped += 1
                continue
            ended = await self._send_to(batch, recipient, messaging)
            if ended is not None:
                return ended
            if batch.throttled_until is not None:
                break
        return await self._finish(batch)

    async def _may_not_send(self, batch: _Batch) -> BatchOutcome | None:
        """Whether this campaign may send anything at all now; its outcome when it may not."""
        campaign = batch.campaign
        if campaign.is_finished or campaign.status is CampaignStatus.PAUSED:
            return BatchOutcome(campaign.id, campaign.status)
        if campaign.status is CampaignStatus.DRAFT:
            # Nothing hands a draft to the worker; if one arrives, it is a bug
            # somewhere else and sending would be the wrong way to find out.
            return BatchOutcome(campaign.id, campaign.status)

        unserved = await self._eligibility.unserved_reason()
        if unserved is not None:
            # **Nothing automated leaves a workspace that is not served**
            # (CMP-02, CMQ-11): suspended by the platform, deleted by its
            # owner, or its subscription suspended for an unpaid invoice.
            # Asked before every batch and again before every recipient, the
            # way cancel is - the lifecycle transitions pause the campaigns
            # they can see, and this is the guard that cannot miss one.
            # Paused with the reason; no send, no attempt spent.
            return await self._outcomes.pause_unserved(campaign, unserved)

        if campaign.send_until is not None and batch.moment >= campaign.send_until:
            # **The deadline has passed** (LIM-06): whoever is still pending is
            # not going to be sent; the campaign completes.
            return await self._outcomes.close_at_deadline(campaign, batch.moment)

        blocked = await self._eligibility.blocking_reason(campaign)
        if blocked is not None:
            reason, detail = blocked
            return await self._outcomes.fail(campaign, detail, reason=reason)
        return None

    async def _must_wait(self, batch: _Batch, quiet: QuietHours) -> BatchOutcome | None:
        """Whether the campaign comes back later with nobody's attempt spent."""
        campaign = batch.campaign
        # **Quiet hours** (TZ-03): night in the workspace's own time. The
        # campaign sends nothing and comes back when the window ends - still
        # scheduled or running, nobody's attempt spent, no lease kept. A
        # scheduled campaign is not started by a batch that cannot send.
        if quiet.closed_to_sends(batch.moment):
            return await self._outcomes.wait(
                campaign, CampaignWaitReason.QUIET_HOURS, until=quiet.reopens_after(batch.moment)
            )
        if not (await limit_for_account(self._session, campaign.account_id)).known:
            # **Fail closed** (LIM-01): nobody has read Meta's messaging limit
            # for this number's portfolio - a number connected before 0110,
            # say, before the deploy step read it. Nothing is sent against an
            # unknown limit; the campaign waits and looks again.
            return await self._outcomes.wait(
                campaign,
                CampaignWaitReason.LIMIT_UNKNOWN,
                until=batch.moment + LIMIT_UNKNOWN_RECHECK,
            )
        return None

    async def _nobody_to_claim(self, batch: _Batch) -> BatchOutcome:
        """Nobody is due: everybody is done, or whoever is left waits for their own moment."""
        campaign = batch.campaign
        deferred_until = await self._recipients.earliest_deferral(campaign.id)
        if deferred_until is not None:
            # Only people deferred by Meta's pair limit remain (CMP-18):
            # not finished, just waiting for the earliest of them.
            if await self._recipients.capped_pending(
                campaign.id, since=batch.moment - self._cap_interval
            ):
                # Everybody left was sent a marketing message in the last
                # 24 hours (FREQ-01): the campaign waits for the first.
                return await self._outcomes.wait(
                    campaign,
                    CampaignWaitReason.CONTACT_CAP,
                    until=max(deferred_until, batch.moment),
                )
            campaign.next_send_at = max(deferred_until, batch.moment)
            campaign.lease_token = None
            clear_wait(campaign)
            return BatchOutcome(campaign.id, campaign.status)
        return self._outcomes.complete(campaign, batch.moment)

    async def _prepare_header(
        self, batch: _Batch, messaging: MessagingService
    ) -> BatchOutcome | None:
        """Have the header file ready before anybody is taken; an outcome when it cannot be."""
        campaign = batch.campaign
        # **The header file, once for the campaign** (HM-04): uploaded - or
        # reused while Meta's id is fresh - before the first recipient is
        # taken, by the worker holding the lease, never per person. Every way
        # it can fail stops or waits the campaign as a whole (HM-06).
        # Read for its format and not held: a template row kept alive for the
        # batch would be the one every later send's registry check is handed,
        # and a pause another sender wrote since would not be seen (CMP-19).
        spec = parameter_spec(
            (
                await require_template(
                    self._session, campaign.template_id, tenant_id=self._tenant_id
                )
            ).components
        )
        if (
            spec is not None
            and spec.header_format in FILE_HEADER_FORMATS
            and campaign.header_media_mode == HeaderMediaMode.PER_RECIPIENT.value
        ):
            # **Each person's own file** (HMR-02): uploaded as the first person
            # who needs it is reached, once per file and connection, under the
            # lease; a file Meta refuses waits its people, never the campaign.
            batch.header.per_recipient = True
        elif spec is not None and spec.header_format in FILE_HEADER_FORMATS:
            prepared = await self._header_upload.header_file(
                campaign,
                token=batch.token,
                lease_until=batch.lease_until,
                clock=batch.clock,
                messaging=messaging,
            )
            if isinstance(prepared, BatchOutcome):
                return prepared
            batch.header.file = prepared
        return None

    async def _ended_before(self, batch: _Batch, quiet: QuietHours) -> BatchOutcome | None:
        """Asked again before every person: is this campaign still to be sent, and by us?"""
        campaign = batch.campaign
        if not await self._campaigns.hold(
            campaign.id, lease_token=batch.token, lease_until=batch.lease_until()
        ):
            # Paused, cancelled, or no longer this worker's, since the
            # previous recipient. A cancel or a pause landing mid-batch
            # stops at the next person rather than after the whole claimed
            # batch (MSG-22, CMP-08); what was already sent stays sent,
            # which is the only honest answer once a message has reached a
            # customer. A worker whose lease was taken over sends nothing
            # more (CMP-01).
            #
            # One conditional statement on the row as it is now, never the
            # snapshot `campaign` was loaded as: `pause()` and `cancel()`
            # commit in other transactions. The lock it takes lasts until
            # the next send intent commits - milliseconds, never across a
            # provider call (ADR-093).
            return await self._outcomes.stopped(campaign, **batch.counted)
        unserved = await self._eligibility.unserved_reason()
        if unserved is not None:
            # Suspended, deleted or unpaid mid-batch: stops at the next
            # person, exactly like a cancel (CMP-02).
            return await self._outcomes.pause_unserved(campaign, unserved, **batch.counted)
        if campaign.send_until is not None and batch.clock() >= campaign.send_until:
            # The deadline passed while this batch was sending (LIM-06).
            closed = await self._outcomes.close_at_deadline(campaign, batch.clock())
            return BatchOutcome(
                campaign.id,
                closed.status,
                sent=batch.sent,
                failed=batch.failed,
                skipped=batch.skipped + closed.skipped,
            )
        if quiet.closed_to_sends(batch.clock()):
            # The window opened while this batch was sending: it stops at
            # the next person, like a pause (TZ-03, CMP-08), and waits.
            return await self._outcomes.wait(
                campaign,
                CampaignWaitReason.QUIET_HOURS,
                until=quiet.reopens_after(batch.clock()),
                **batch.counted,
            )
        return None

    async def _send_to(
        self, batch: _Batch, recipient: CampaignRecipient, messaging: MessagingService
    ) -> BatchOutcome | None:
        """Send one taken person's copy and count it.

        Returns an outcome when the batch ended with this person. `throttled_until` says
        instead that the batch stops here and the campaign comes back then.
        """
        campaign = batch.campaign
        try:
            delivered = await self._deliver_with_header(
                campaign,
                recipient,
                messaging=messaging,
                now=batch.moment,
                header=batch.header,
                token=batch.token,
                lease_until=batch.lease_until,
                clock=batch.clock,
            )
        except _BatchEndedError as ended:
            # The header file was refused twice, or could not be uploaded
            # again: the campaign stopped as a whole (HM-06).
            return ended.outcome
        except ProviderUnreachableError:
            return await self._unreachable(batch, recipient)
        except ConnectionThrottledError as error:
            # The number's shared allowance is spent (ADR-123), or the
            # provider throttled it (OMNI-035). Either way nothing reached
            # the customer - the allowance refuses before staging, and a
            # throttled send is recorded undelivered - so the recipient is
            # unlinked from any such message and stays pending with no
            # attempt spent. The rest of the batch would meet the same
            # answer, so the campaign waits for the window instead.
            recipient.message_id = None
            batch.throttled_until = error.retry_at
            return None
        except ChannelPausedError:
            # The channel is paused (OMNI-031). Refused before anything was
            # staged, so the recipient is untouched; the campaign waits.
            batch.throttled_until = batch.moment + PAUSED_RECHECK
            return None
        except PortfolioLimitReachedError as reached:
            # **The portfolio's campaign share of Meta's limit is used for
            # this moving 24 hours** (LIM-04). Refused under the
            # portfolio's lock before anything was staged: this person is
            # untouched - no attempt, still pending - and so is everybody
            # after them. The campaign waits until the first person
            # counted leaves the window, and carries on by itself.
            return await self._outcomes.wait(
                campaign,
                CampaignWaitReason.DAILY_LIMIT,
                until=reached.resumes_at,
                **batch.counted,
            )
        except MessagingLimitUnknownError:
            # Nobody has read the limit (LIM-01): nothing is sent.
            return await self._outcomes.wait(
                campaign,
                CampaignWaitReason.LIMIT_UNKNOWN,
                until=batch.clock() + LIMIT_UNKNOWN_RECHECK,
                **batch.counted,
            )
        except _CampaignWideRefusalError as refusal:
            return await self._refused_for_everybody(batch, refusal)
        except (DependencyUnavailableError, ProviderConnectionRefusedError) as error:
            return await self._number_refused(batch, recipient, error)
        if delivered is None:
            # Re-taken after the header file was uploaded again, and owned
            # by somebody else by then: not this worker's to send.
            return None
        if isinstance(delivered, _Deferred):
            batch.deferred += 1
            batch.reached_provider = True
        elif delivered is RecipientStatus.SENT:
            batch.sent += 1
            batch.reached_provider = True
        elif delivered is RecipientStatus.SKIPPED:
            batch.skipped += 1
        else:
            batch.failed += 1
            batch.reached_provider = True
        await record_campaign_send(
            "deferred" if isinstance(delivered, _Deferred) else _send_outcome(recipient, delivered)
        )
        return None

    async def _unreachable(
        self, batch: _Batch, recipient: CampaignRecipient
    ) -> BatchOutcome | None:
        """Meta did not answer at all: the campaign waits, and is paused when it lasts."""
        campaign = batch.campaign
        # Meta could not be reached at all (CMP-07). Nothing was
        # delivered and nothing about this person caused it, so they
        # are unlinked from the undelivered message, keep every
        # attempt, and the campaign waits. Every other recipient would
        # meet the same outage; spending their attempts on it used to
        # cost a campaign its audience. Paused once the outage has
        # outlasted the bound, so it is not retried silently for ever.
        recipient.message_id = None
        since = campaign.provider_unreachable_since or batch.moment
        campaign.provider_unreachable_since = since
        if batch.clock() - since >= self._provider_unreachable_pause:
            if not await self._campaigns.hold(
                campaign.id, lease_token=batch.token, lease_until=batch.lease_until()
            ):
                return await self._outcomes.stopped(campaign, **batch.counted)
            return await self._outcomes.pause_unserved(
                campaign,
                CampaignStopReason.PROVIDER_UNREACHABLE,
                **batch.counted,
            )
        batch.throttled_until = batch.clock() + PROVIDER_UNREACHABLE_BACKOFF
        return None

    async def _refused_for_everybody(
        self, batch: _Batch, refusal: _CampaignWideRefusalError
    ) -> BatchOutcome:
        """The template is refused: one failed campaign, not one failure per person."""
        campaign = batch.campaign
        # The template is refused for everybody (CMP-05, CMP-19): the
        # campaign fails once with the reason and Meta's code, and the
        # recipients after this one are never asked.
        if not await self._campaigns.hold(
            campaign.id, lease_token=batch.token, lease_until=batch.lease_until()
        ):
            return await self._outcomes.stopped(campaign, **batch.counted)
        return await self._outcomes.fail(campaign, refusal.detail, reason=refusal.reason)

    async def _number_refused(
        self,
        batch: _Batch,
        recipient: CampaignRecipient,
        error: DependencyUnavailableError | ProviderConnectionRefusedError,
    ) -> BatchOutcome:
        """The number's credential or connection is refused: the campaign stops once."""
        campaign = batch.campaign
        # A credential that is missing, or one Meta refuses. Neither is
        # this recipient's problem and neither is fixable by trying the
        # next one. Left as a per-recipient failure the first would
        # loop forever without ever exhausting anyone's attempts,
        # staging a message row per recipient per sweep on a deployment
        # that cannot send at all; the second would burn the whole
        # audience's attempts one person at a time (MSG-18).
        #
        # The recipient this happened to is left pending, its attempts
        # untouched. Its message is recorded UNDELIVERED - Meta read
        # the request and refused it - so the link is cleared: on
        # resume this person is sent, not abandoned as unconfirmed
        # (CMP-11). The campaign has stopped, so nothing picks it up
        # until somebody restarts it, once the credential is fixed.
        recipient.message_id = None
        if not await self._campaigns.hold(
            campaign.id, lease_token=batch.token, lease_until=batch.lease_until()
        ):
            return await self._outcomes.stopped(campaign, **batch.counted)
        return await self._outcomes.fail(
            campaign,
            str(error),
            reason=(
                CampaignStopReason.CONNECTION_REFUSED
                if isinstance(error, ProviderConnectionRefusedError)
                and not isinstance(error, ProviderAuthError)
                else CampaignStopReason.CREDENTIAL_REFUSED
            ),
        )

    async def _finish(self, batch: _Batch) -> BatchOutcome:
        """Say when the campaign may send again, let it go, and complete it if it is done."""
        campaign = batch.campaign
        if not await self._campaigns.hold(campaign.id, lease_token=batch.token, lease_until=None):
            # Paused, cancelled or taken over while the last recipient was
            # in flight: the campaign's state is someone else's to write now.
            # Without this, a `complete` here overwrote a cancel that landed
            # after the last send.
            return await self._outcomes.stopped(campaign, **batch.counted)

        # Rate limiting, stored rather than slept. A sleep would hold the lock
        # and would not survive a restart; a timestamp does both.
        # From when the batch ended, not when the sweep began (CMP-20): a
        # batch that took a minute of slow sends would otherwise have spent
        # its pacing interval before it finished, and the next one followed
        # sooner than the rate allows.
        campaign.next_send_at = batch.clock() + timedelta(
            minutes=len(batch.claimed) / campaign.messages_per_minute
        )
        if batch.throttled_until is not None and batch.throttled_until > campaign.next_send_at:
            # Its own rate, or the connection's window - whichever is later.
            campaign.next_send_at = batch.throttled_until
        # The batch is over, and with it this worker's claim.
        campaign.lease_token = None
        # It sent, or tried: whatever it was waiting for is over.
        clear_wait(campaign)
        # A batch that ran resets the run of failed ones (CMP-20).
        campaign.consecutive_batch_failures = 0
        if batch.reached_provider:
            # Meta answered: whatever outage there was is over (CMP-07).
            campaign.provider_unreachable_since = None

        # Flushed first: the session does not autoflush, so the last
        # recipient's outcome was not yet in the count and a finished campaign
        # completed only on the next sweep.
        await self._session.flush()
        remaining = await self._recipients.pending_count(campaign.id)
        if remaining == 0:
            self._outcomes.complete(campaign, batch.moment)

        logger.info(
            "campaign.batch_sent",
            extra={
                "campaign_id": str(campaign.id),
                "sent": batch.sent,
                "failed": batch.failed,
                "skipped": batch.skipped,
                "remaining": remaining,
            },
        )
        return BatchOutcome(
            campaign_id=campaign.id,
            status=campaign.status,
            **batch.counted,
        )

    async def _deliver_with_header(
        self,
        campaign: Campaign,
        recipient: CampaignRecipient,
        *,
        messaging: MessagingService,
        now: datetime,
        header: HeaderState,
        token: uuid.UUID | None,
        lease_until: Callable[[], datetime | None],
        clock: Callable[[], datetime],
    ) -> RecipientStatus | _Deferred | None:
        """`_deliver`, sent again once after a fresh upload if Meta refuses the header file.

        Meta's 131053 ("Unable to upload the media used in the message") is the
        only code it documents for a file a send could not use; it names no
        code for an expired id (Error codes, read 2026-10-15). The first such
        answer re-uploads and re-sends **that recipient only** - Meta refused
        the request, so it provably delivered nothing. A second, for anyone in
        the batch, fails the campaign `header_media_refused`: two requests in
        all for that cause. Returns None when the person was taken by another
        worker between the two sends.
        """
        if header.per_recipient:
            return await self._deliver_personal_header(
                campaign,
                recipient,
                messaging=messaging,
                now=now,
                header=header,
                token=token,
                lease_until=lease_until,
                clock=clock,
            )
        try:
            return await self._deliver(
                campaign,
                recipient,
                messaging=messaging,
                now=now,
                header_file=header.file,
                at=clock(),
            )
        except _HeaderFileRejectedError:
            pass
        if header.reuploaded:
            raise _BatchEndedError(await self._header_upload.header_refused(campaign, token=token))
        header.reuploaded = True
        await record_campaign_event("header_media_reupload_on_send")
        prepared = await self._header_upload.header_file(
            campaign,
            token=token,
            lease_until=lease_until,
            clock=clock,
            messaging=messaging,
            again=True,
        )
        if isinstance(prepared, BatchOutcome):
            raise _BatchEndedError(prepared)
        header.file = prepared
        if not await self._campaigns.hold(
            campaign.id, lease_token=token, lease_until=lease_until()
        ):
            raise _BatchEndedError(
                await self._outcomes.stopped(campaign, sent=0, failed=0, skipped=0)
            )
        if await self._recipients.take(recipient) is None:
            return None
        try:
            return await self._deliver(
                campaign,
                recipient,
                messaging=messaging,
                now=now,
                header_file=header.file,
                at=clock(),
            )
        except _HeaderFileRejectedError:
            raise _BatchEndedError(
                await self._header_upload.header_refused(campaign, token=token)
            ) from None

    async def _deliver_personal_header(
        self,
        campaign: Campaign,
        recipient: CampaignRecipient,
        *,
        messaging: MessagingService,
        now: datetime,
        header: HeaderState,
        token: uuid.UUID | None,
        lease_until: Callable[[], datetime | None],
        clock: Callable[[], datetime],
    ) -> RecipientStatus | _Deferred | None:
        """One person sent with their own header file (HMR-01, HMR-02).

        The file frozen on the recipient, or the campaign's default. A file
        Meta refused three times skips its people `header_media_refused`; a
        refusal before that, or a send Meta refused for the file (131053),
        defers the person - no attempt spent - and the campaign goes on with
        everybody else.
        """
        file_id = recipient.header_media_id or campaign.header_media_id
        if file_id is None:  # pragma: no cover - composition requires a default
            raise _BatchEndedError(
                await self._header_upload.header_stop(
                    campaign, token=token, pause=CampaignStopReason.HEADER_MEDIA_UNAVAILABLE
                )
            )
        if self._header_upload.file_refusals(campaign, file_id) >= HEADER_FILE_REFUSALS_BEFORE_SKIP:
            return self._outcomes.skip(
                recipient,
                "WhatsApp refused this person's header file.",
                RecipientReason.HEADER_MEDIA_REFUSED,
            )
        parameter = header.files.get(file_id)
        if parameter is None:
            prepared = await self._header_upload.recipient_header_file(
                campaign,
                file_id,
                header=header,
                token=token,
                lease_until=lease_until,
                clock=clock,
                messaging=messaging,
            )
            if isinstance(prepared, BatchOutcome):
                raise _BatchEndedError(prepared)
            if prepared is None:
                if (
                    self._header_upload.file_refusals(campaign, file_id)
                    >= HEADER_FILE_REFUSALS_BEFORE_SKIP
                ):
                    return self._outcomes.skip(
                        recipient,
                        "WhatsApp refused this person's header file.",
                        RecipientReason.HEADER_MEDIA_REFUSED,
                    )
                # Not uploaded yet - paced, or refused once: this person waits.
                recipient.not_before = clock() + PROVIDER_UNREACHABLE_BACKOFF
                return _DEFERRED
            header.files[file_id] = prepared
            parameter = prepared
            if not await self._campaigns.hold(
                campaign.id, lease_token=token, lease_until=lease_until()
            ):
                raise _BatchEndedError(
                    await self._outcomes.stopped(campaign, sent=0, failed=0, skipped=0)
                )
            if await self._recipients.take(recipient) is None:
                return None
        try:
            return await self._deliver(
                campaign,
                recipient,
                messaging=messaging,
                now=now,
                header_file=parameter,
                at=clock(),
            )
        except _HeaderFileRejectedError:
            # Meta could not use the id on a send: nothing was delivered. The
            # file is uploaded again for the next person who needs it, and this
            # one waits; a file refused often enough skips its people.
            header.files.pop(file_id, None)
            await self._header_upload.forget_header_upload(campaign, file_id)
            await self._header_upload.count_refusal(
                campaign, file_id, token=token, lease_until=lease_until
            )
            recipient.not_before = clock() + PROVIDER_UNREACHABLE_BACKOFF
            return _DEFERRED

    async def _deliver(
        self,
        campaign: Campaign,
        recipient: CampaignRecipient,
        *,
        messaging: MessagingService,
        now: datetime,
        header_file: HeaderFileParameter | None = None,
        at: datetime | None = None,
    ) -> RecipientStatus | _Deferred:
        """Send one person's copy and record what happened to it.

        `at` is the worker's clock at this send - what the business-initiated
        ledger dates it with (LIM-03).
        """
        contact = await find_contact(self._session, recipient.contact_id, tenant_id=self._tenant_id)
        if contact is None:
            return self._outcomes.skip(
                recipient, "This contact no longer exists.", RecipientReason.CONTACT_GONE
            )
        left_out = await self._left_out(campaign, recipient, contact)
        if left_out is not None:
            return left_out
        conversation = await self._conversation_for(campaign, recipient, contact)
        if isinstance(conversation, RecipientStatus):
            return conversation
        message = await self._ask(
            campaign,
            recipient,
            conversation,
            messaging=messaging,
            header_file=header_file,
            at=at or now,
        )
        if not isinstance(message, Message):
            return message
        if message.delivery_uncertain:
            # Meta did not answer and there is no way to ask what it did with
            # the request. Terminal: a broadcast that retries an unconfirmed
            # send is a broadcast that sends some people two copies.
            return self._outcomes.abandon_recipient(
                recipient,
                "WhatsApp did not confirm this message, so it was not sent again.",
            )

        if message.status is MessageStatus.FAILED:
            return await self._rejected(
                recipient, message, now=now, with_header_file=header_file is not None
            )
        return self._delivered(campaign, recipient, message, now=now)

    async def _left_out(
        self, campaign: Campaign, recipient: CampaignRecipient, contact: Contact
    ) -> RecipientStatus | None:
        """Whether this person must not be asked for at all: opted out, or perhaps sent already."""
        if not await accepts_marketing(
            self._session,
            contact.id,
            await self._eligibility.channel_of(campaign),
            tenant_id=self._tenant_id,
        ):
            # Checked again here, not only when the audience was built. Somebody
            # who opts out while a campaign is running must not receive the rest
            # of it - on the channel this campaign sends on (ENT-19).
            return self._outcomes.skip(
                recipient, "This contact has opted out of campaigns.", RecipientReason.OPTED_OUT
            )

        if recipient.message_id is not None:
            # **A pending recipient naming a message is one whose send did not
            # resolve** - unless the message itself says it provably did not
            # leave (CMP-11, ADR-140). `fail_recipient` clears the link when
            # Meta refused one person; a campaign stopped by a refused
            # credential or connection leaves its in-flight recipient linked
            # to a message recorded UNDELIVERED - Meta read the request and
            # declined it, nothing reached the customer - and resuming must
            # send that person, not abandon them (audit P10: 4 of 5).
            #
            # Read from the message's own delivery state, never inferred from
            # the campaign's status. Anything else - REQUESTED above all, a
            # worker that stopped between the send intent and Meta's answer -
            # is unknowable, and is abandoned, never resent (ADR-093).
            if await message_delivery_state(
                self._session, recipient.message_id, tenant_id=self._tenant_id
            ) is (MessageDeliveryState.UNDELIVERED):
                recipient.message_id = None
            else:
                return self._outcomes.abandon_recipient(
                    recipient,
                    "An earlier attempt could not be confirmed, so it was not sent again.",
                )
        return None

    async def _conversation_for(
        self, campaign: Campaign, recipient: CampaignRecipient, contact: Contact
    ) -> Conversation | RecipientStatus:
        """The conversation this copy goes through, on the campaign's own number (OMNI-004)."""
        conversation = None
        if recipient.conversation_id is not None:
            # A retry: the conversation the first attempt resolved.
            conversation = await find_conversation(
                self._session, recipient.conversation_id, tenant_id=self._tenant_id
            )
        if conversation is None:
            conversation, _ = await open_conversation(
                self._session,
                contact_id=contact.id,
                account_id=campaign.account_id,
                tenant_id=self._tenant_id,
            )
            await self._session.flush()
        # **A campaign sends through its own connection, to the identity it was
        # built for, and nowhere else** (OMNI-004). Whatever the recipient row
        # names, a conversation on another number or with another customer is
        # refused rather than sent through.
        if conversation.account_id != campaign.account_id or conversation.contact_id != contact.id:
            return self._outcomes.skip(
                recipient,
                "This copy names a conversation outside this campaign's number.",
                RecipientReason.OTHER_CONNECTION,
            )
        if recipient.participant_identity_id is None:
            # A recipient materialised before identities existed: record the
            # identity it is going to now, so the row still answers who.
            recipient.participant_identity_id = conversation.participant_identity_id
        elif recipient.participant_identity_id != conversation.participant_identity_id:
            return self._outcomes.skip(
                recipient,
                "This contact's conversation no longer addresses the identity this "
                "campaign was built for.",
                RecipientReason.IDENTITY_CHANGED,
            )
        recipient.conversation_id = conversation.id
        return conversation

    async def _ask(
        self,
        campaign: Campaign,
        recipient: CampaignRecipient,
        conversation: Conversation,
        *,
        messaging: MessagingService,
        header_file: HeaderFileParameter | None,
        at: datetime,
    ) -> Message | RecipientStatus | _Deferred:
        """Write this person's copy and hand it to Meta: the message, or why there is none."""

        def link(message: Message) -> None:
            """Name the send on this row, inside the transaction that commits it.

            So a worker that dies between the commit and Meta's answer leaves a
            recipient that says "a message was staged for me" rather than one
            that looks untouched and is sent again.
            """
            recipient.message_id = message.id

        rendered = (
            Rendered.from_dict(recipient.rendered_parameters)
            if recipient.rendered_parameters
            else None
        )
        if rendered is not None and rendered.contact_id != recipient.contact_id:
            # Values resolved for somebody else are never sent (CR-15): this
            # person is left out rather than sent a stranger's name.
            return self._outcomes.skip(
                recipient,
                "This copy's values were not written for this contact.",
                RecipientReason.IDENTITY_CHANGED,
            )
        template = await require_template(
            self._session, campaign.template_id, tenant_id=self._tenant_id
        )
        spec = parameter_spec(template.components)
        if spec is None:  # pragma: no cover - `blocking_reason` refused it first
            raise _CampaignWideRefusalError(
                CampaignStopReason.TEMPLATE_PARAMETERS_REFUSED,
                "This template's components are not known yet.",
            )
        try:
            return await messaging.send_template(
                conversation_id=conversation.id,
                name=template.name,
                language=template.language,
                # Every component the template's spec needs - header, body,
                # buttons - in Meta's shape (CMP-05). The body alone was sent
                # before, and Meta refused every recipient for the rest.
                components=send_components(
                    spec,
                    personal(
                        CampaignParameters.from_campaign(
                            campaign.variables,
                            campaign.template_parameters,
                            # The one id the campaign's upload returned, the
                            # same for everybody (HM-04).
                            header_file=header_file,
                        ),
                        rendered,
                    ),
                ),
                sent_by_id=campaign.created_by_id,
                link=link,
                # Recorded as a campaign rather than inferred from
                # `sent_by_id`, which names the person who *set the campaign
                # up* and made every broadcast read as their own reply
                # (MSG-16).
                origin=MessageOrigin.CAMPAIGN,
                # Reserved in the business-initiated ledger against the
                # portfolio's campaign share, at the worker's clock (LIM-04).
                at=at,
                campaign_id=campaign.id,
            )
        except ProviderConnectionRefusedError:
            # Let out rather than filed against this recipient. The credential
            # - or the connection itself (OMNI-035) - is refused for the whole
            # number, so working through the audience would spend one attempt
            # budget per person discovering the same dead token and end with no
            # single thing to tell anybody (MSG-18). `dispatch_batch` fails the
            # campaign once instead.
            raise
        except (
            ConnectionThrottledError,
            ChannelPausedError,
            ProviderUnreachableError,
            PortfolioLimitReachedError,
            MessagingLimitUnknownError,
        ):
            # Not this recipient's failure: `dispatch_batch` waits for the
            # window, for the outage to pass (CMP-07), or for the portfolio's
            # moving 24 hours to free a place (LIM-04).
            raise
        except ContactFrequencyCapError as capped:
            # **One marketing message per person per 24 hours** (FREQ-01):
            # another campaign, or a colleague, reached this person less than
            # a day ago. Refused by the claim before anything was staged, so
            # no attempt is spent: the person waits for their moment, and the
            # campaign goes on with the others - unless the deadline comes
            # first, when they are skipped.
            until = capped.available_at + CONTACT_CAP_MARGIN
            if campaign.send_until is not None and until >= campaign.send_until:
                return self._outcomes.skip(
                    recipient, _CONTACT_CAPPED, RecipientReason.CONTACT_FREQUENCY_CAP
                )
            recipient.not_before = until
            return _DEFERRED
        except TemplateRefusedError as error:
            # The registry refuses the template - withdrawn by Meta through
            # another send since this batch began. Nothing was staged and this
            # recipient spends nothing; every later one would meet the same
            # refusal, so the campaign stops here (CMP-19).
            raise _CampaignWideRefusalError(
                CampaignStopReason.TEMPLATE_WITHDRAWN, error.message
            ) from error
        except (ExternalServiceError, RateLimitedError, ValidationError) as error:
            return self._outcomes.fail_recipient(recipient, str(error))

    async def _rejected(
        self,
        recipient: CampaignRecipient,
        message: Message,
        *,
        now: datetime,
        with_header_file: bool,
    ) -> RecipientStatus | _Deferred:
        """Meta read the request and refused it: whose refusal it is, by its code."""
        # The messaging service records a rejected send rather than raising,
        # so a refusal arrives as a row state - with Meta's code on it.
        code = message.failure_code
        if code == HEADER_MEDIA_REJECTED_CODE and with_header_file:
            # **About the header file, not this person** (HM-06): Meta no
            # longer knows the id, or cannot use the file. Meta read the
            # request and refused it - nothing was delivered - so the
            # person keeps every attempt and is sent again once, after a
            # fresh upload; a second such answer fails the campaign.
            recipient.message_id = None
            raise _HeaderFileRejectedError()
        if code in TEMPLATE_PARAMETER_CODES or code in TEMPLATE_WITHDRAWN_CODES:
            # **A fact about the template, not this person** (CMP-05,
            # CMP-19). Meta refuses the parameters (132000, 132012,
            # 131008) or the template itself (132001, 132015, 132016)
            # for everybody, so the one asked spends its attempt and the
            # campaign stops: one request, not one per recipient. A
            # parameter refusal does not pause the template, which still
            # works with the right parameters (M25).
            self._outcomes.fail_recipient(
                recipient, message.failure_reason or "Rejected by WhatsApp."
            )
            raise _CampaignWideRefusalError(
                (
                    CampaignStopReason.TEMPLATE_PARAMETERS_REFUSED
                    if code in TEMPLATE_PARAMETER_CODES
                    else CampaignStopReason.TEMPLATE_WITHDRAWN
                ),
                (
                    f"WhatsApp refused this template's parameters (code {code})."
                    if code in TEMPLATE_PARAMETER_CODES
                    else f"WhatsApp refused this template (code {code})."
                ),
            )
        if code == MARKETING_OPTED_OUT_CODE:
            # The person stopped marketing messages in WhatsApp; their
            # consent on this channel already says so (OMNI-046). Never
            # retried.
            recipient.attempts += 1
            recipient.message_id = None
            return self._outcomes.skip(
                recipient,
                message.failure_reason or "The customer stopped marketing messages.",
                RecipientReason.RECIPIENT_OPTED_OUT_AT_PROVIDER,
            )
        if code is not None and code in TERMINAL_PER_PERSON_CODES:
            # **Meta says asking again soon only fails again** (CMP-06):
            # 131049, its per-user marketing limit - "wait at least 24
            # hours" - and 131026, undeliverable to this person. The
            # person fails at once; the campaign goes on.
            recipient.attempts += 1
            recipient.message_id = None
            recipient.status = RecipientStatus.FAILED
            recipient.reason_code = TERMINAL_PER_PERSON_CODES[code]
            if code == MARKETING_LIMIT_PER_USER_CODE:
                # Meta: "wait at least 24 hours before resending" - so
                # this workspace sends the person no marketing for a day,
                # whatever campaign asks next (LIM-08, FREQ-01).
                await push_contact_cap(
                    self._session,
                    tenant_id=self._tenant_id,
                    contact_id=recipient.contact_id,
                    at=now,
                )
            recipient.last_error = (message.failure_reason or "Rejected by WhatsApp.")[
                :MAX_ERROR_LENGTH
            ]
            return RecipientStatus.FAILED
        if code == PAIR_RATE_LIMIT_CODE:
            # Meta's limit on this number and this person (131056, CMP-18):
            # other people are not affected. This one waits, keeping every
            # attempt; the batch goes on to the next.
            recipient.message_id = None
            recipient.not_before = now + PAIR_RATE_LIMIT_DEFERRAL
            return _DEFERRED
        return self._outcomes.fail_recipient(
            recipient, message.failure_reason or "Rejected by WhatsApp."
        )

    def _delivered(
        self,
        campaign: Campaign,
        recipient: CampaignRecipient,
        message: Message,
        *,
        now: datetime,
    ) -> RecipientStatus:
        """Meta took it: the person is done, and the message is counted."""
        recipient.status = RecipientStatus.SENT
        recipient.sent_at = now
        recipient.message_id = message.id
        recipient.last_error = None
        recipient.reason_code = None
        # A campaign message is metered twice on purpose, and the two figures
        # answer different questions. The messaging service already counted it
        # as a message sent, which is what a messaging allowance is spent from;
        # this counts it as campaign traffic, which is what a workspace looks at
        # when a broadcast costs more than it expected. What makes the pair
        # safe from double counting is the per-recipient claim (`take`), not
        # the row's state alone: with two workers the row once read `sent`
        # once while two copies - and two meters - had gone (CMP-01). The
        # claim lets one worker send this person; the row moves to SENT in
        # this same transaction and is never claimed again.
        self._usage.record(
            UsageEventType.CAMPAIGN_MESSAGE,
            occurred_at=now,
            meta={"campaign_id": str(campaign.id), "message_id": str(message.id)},
        )
        return RecipientStatus.SENT


__all__ = [
    "CONTACT_CAP_MARGIN",
    "DEFAULT_CONTACT_CAP_INTERVAL",
    "HEADER_FILE_REFUSALS_BEFORE_SKIP",
    "HEADER_MEDIA_REJECTED_CODE",
    "LIMIT_UNKNOWN_RECHECK",
    "MARKETING_LIMIT_PER_USER_CODE",
    "PAIR_RATE_LIMIT_DEFERRAL",
    "TERMINAL_PER_PERSON_CODES",
    "CampaignLease",
    "CampaignSending",
]
