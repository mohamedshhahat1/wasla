"""Sending the follow-ups that came due, or recording why they were not sent.

**Sending obeys WhatsApp's rules or does not happen.** Inside the 24-hour
service window, free text. Outside it, an approved template or nothing at all.
"Nothing at all" is a recorded outcome (`SKIPPED`) rather than a silent
discard, because the business needs to know the nudge it configured never went.

**A colleague taking the conversation over stops the agent's nudges, and a
customer who asked not to be marketed at stops every nudge.** Both are re-read
at dispatch rather than trusted from scheduling, because hours pass between the
two moments and both facts change in that gap. Neither was checked at all: a
follow-up fired underneath a person who had taken the conversation over -
defeating the product's own mechanism for stopping the AI - and fired at
somebody who had written STOP (MSG-05, MSG-06).

A colleague's *own* reminder is not the AI, and a human-owned conversation is
exactly where one belongs: it is accepted there, survives a takeover, and is
sent (PD-CRM-1). It used to be accepted with a 201 and then always skipped,
which made the documented way to use the feature a guaranteed no-op (CRM-08).

**A follow-up has one honest ending.** The sweep's claim is a token of its own,
so a reschedule or a cancel that lands while a row is claimed takes it back from
the sweep instead of racing it; once the send intent has committed, neither is
possible, and the caller is told so instead of being told "cancelled" about a
message on the customer's phone (CRM-09, CRM-10).

The opt-out rule needs stating, because the codebase applies it unevenly on
purpose. A campaign honours it and an AI reply does not, and both are right: a
customer refusing marketing has not refused an answer to their own question. A
follow-up sits between the two and is filed with the campaign, because it is
unsolicited and automated - nobody asked for it, and it arrives after the
conversation has gone quiet. See `docs/CAMPAIGNS.md`.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.agents.public import answering_agent, build_window
from app.modules.billing.public import CHANNEL_NOT_IN_PLAN_DETAIL, EntitlementService
from app.modules.channels.contracts import MessageOrigin, MessageStatus
from app.modules.channels.gateway.outcomes import ProviderConnectionRefusedError
from app.modules.channels.gateway.policy import (
    FollowUpAction,
    PolicyRefusalError,
    text_length,
)
from app.modules.channels.gateway.registry import (
    PAUSED_RECHECK,
    ChannelPausedError,
    ChannelRegistry,
    ChannelUnavailableError,
    default_registry,
)
from app.modules.channels.gateway.throughput import ConnectionThrottledError
from app.modules.channels.public import (
    PortfolioLimitReachedError,
)
from app.modules.contacts.public import accepts_marketing
from app.modules.conversations.public import (
    Conversation,
    ConversationMode,
    ConversationStatus,
    Message,
    MessagingService,
    conversation_messages,
    lock_conversation,
)
from app.modules.follow_ups.models.follow_up import (
    MAX_DEFERRALS,
    MEMBER_REVOKED_REASON,
    FollowUp,
    FollowUpDeferReason,
    FollowUpStatus,
)
from app.modules.follow_ups.models.follow_up_sequence import (
    SequenceEndReason,
    SequenceSkipReason,
    end_reason_for,
)
from app.modules.follow_ups.repository import FollowUpRepository
from app.modules.follow_ups.services.follow_up_message_checks import header_media, template_refusal
from app.modules.follow_ups.services.follow_up_sequences import SequenceService
from app.modules.follow_ups.services.follow_up_writer import (
    StepAnswer,
    StepRequest,
    step_instructions,
)
from app.modules.leads.public import ActorKind
from app.modules.usage.public import UsageEventType, UsageRecorder
from app.modules.workspaces.public import (
    QuietHours,
    Tenant,
    find_active_membership,
    workspace_is_served,
)
from app.shared.config.settings import Settings
from app.shared.exceptions import (
    ExternalServiceError,
    RateLimitedError,
    ValidationError,
)
from app.shared.observability.logging import get_logger
from app.shared.observability.telemetry import record_follow_up_defer, record_follow_up_step
from app.shared.storage.storage import MediaStorage

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class StepPreparation:
    """A step's first part: finished already (`outcome`), or a model call to make."""

    outcome: DispatchOutcome | None = None
    request: StepRequest | None = None


@dataclass(frozen=True, slots=True)
class DispatchOutcome:
    """What happened when a due follow-up was dealt with."""

    follow_up: FollowUp
    status: FollowUpStatus
    detail: str | None = None


class FollowUpSending:
    """Dispatches the due follow-ups of one workspace, for the worker that claimed them."""

    def __init__(
        self,
        *,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        settings: Settings | None = None,
        messaging: MessagingService | None = None,
        channels: ChannelRegistry | None = None,
        storage: MediaStorage | None = None,
    ) -> None:
        """`settings` builds the messaging service; `messaging` overrides it.

        Injecting `messaging` lets a test drive the compliance branches without
        a WhatsApp account, which is the whole reason it is a parameter rather
        than something built inline.
        """
        self._session = session
        self._tenant_id = tenant_id
        self._settings = settings
        self._messaging = messaging
        # Where a follow-up template's header file is read from (HMT-03).
        self._storage = storage
        # What a due follow-up may do is its conversation's channel's rule
        # (OMNI-008), not a WhatsApp window written into this service.
        self._channels = channels or default_registry()
        self._follow_ups = FollowUpRepository(session, tenant_id=tenant_id)

    async def dispatch(self, follow_up: FollowUp) -> DispatchOutcome:
        """Send one due follow-up, or record why it was not sent.

        This is the compliance boundary. Inside the service window free text is
        allowed; outside it Meta accepts approved templates only, so a follow-up
        with no template is `SKIPPED` rather than attempted. Skipping is not a
        failure and is never retried: the window will not reopen on its own, and
        retrying would be a queue of messages that can never legally send.
        """
        if not follow_up.is_pending:
            # Something else finished it between the claim and now.
            return DispatchOutcome(follow_up, follow_up.status, "Already resolved.")

        # The claim this dispatch runs under. The outcome after the send is
        # written only while the row still carries it (CRM-09).
        claim = follow_up.claim_token

        if follow_up.message_id is not None:
            # **A pending follow-up naming a message is one whose send did not
            # resolve.** `_fail` clears the link when Meta refused - nothing was
            # delivered, so the next attempt makes a new message - and success
            # is not pending. So reaching here means a previous attempt
            # committed a send intent and its worker then stopped, and whether
            # Meta took that message is not knowable: there is no idempotency
            # key on the send endpoint and no lookup to ask with. Terminal
            # rather than retried, because the alternative is somebody
            # receiving the same nudge twice because a process died at the
            # wrong instant (ADR-093).
            return self._abandon(
                follow_up,
                "An earlier attempt could not be confirmed, so this was not sent again.",
            )

        messaging = self._messaging
        if messaging is None:
            if self._settings is None:
                raise RuntimeError("FollowUpSending needs settings or a messaging service to send.")
            messaging = MessagingService(
                session=self._session,
                settings=self._settings,
                tenant_id=self._tenant_id,
            )

        if follow_up.is_sequence_step:
            # A step is written by the AI between two transactions, so it is
            # the worker's to dispatch in three parts (FUS-04).
            raise RuntimeError("A sequence step is dispatched with prepare_step / finish_step.")

        if not await self._workspace_is_served():
            # **No automated message leaves a workspace that is not being
            # served** (TOOL-04, PD-TOOLS-06). Every other pre-send fact here is
            # re-read because hours pass between scheduling and sending; the
            # workspace's own lifecycle was the one that was not, so a
            # suspended or deleted workspace went on delivering nudges a model
            # had composed - the one place a tool's effect was both
            # customer-visible and detached from every check the AI path makes.
            #
            # Terminal rather than postponed, and that is deliberate
            # (PD-TOOLS-06): a nudge suppressed during a suspension must not
            # arrive weeks later as a surprise when the workspace is restored.
            # The customer has moved on and the message is about a conversation
            # they no longer remember.
            #
            # The second of two guards. Lifecycle transitions cancel the pending
            # agent nudges they can see; this one is authoritative, because it
            # runs immediately before the send and cannot be missed by a
            # transition that happened while the sweep already held the row.
            return self._skip(
                follow_up,
                "The workspace was not being served when the follow-up came due.",
            )

        # Share-locked until the send intent commits, so a takeover cannot slip
        # between the mode read below and the decision to send: it waits for
        # the intent, and a takeover that committed first is what this reads.
        conversation = await lock_conversation(
            self._session, follow_up.conversation_id, share=True, tenant_id=self._tenant_id
        )
        if conversation.status is ConversationStatus.CLOSED:
            return self._skip(
                follow_up, "The conversation was closed before the follow-up was due."
            )

        if conversation.mode is ConversationMode.HUMAN and follow_up.created_by_kind is (
            ActorKind.AGENT
        ):
            # A colleague owns this conversation, and this nudge is the
            # agent's. Handing it over is the documented way to stop the AI,
            # and an AI nudge arriving underneath somebody who is
            # mid-conversation with the customer makes that promise false in
            # the most visible way available (MSG-05).
            #
            # The second of two guards. A takeover cancels the agent's pending
            # follow-ups at the moment of handover, which handles the ordinary
            # case; this one handles the race, because the mode can change
            # between the sweep claiming this row and the send leaving.
            #
            # A colleague's own reminder is not refused here: it is a person's
            # message on a conversation a person owns (PD-CRM-1).
            return self._skip(
                follow_up,
                "A colleague has taken this conversation over.",
            )

        if follow_up.created_by_kind is ActorKind.USER and not await self._creator_is_member(
            follow_up
        ):
            # The colleague who asked for this reminder has left. Their removal
            # cancels what it can see; this is the one that a retry or a claim
            # carried past it (PD-CRM-8).
            follow_up.release_claim()
            follow_up.status = FollowUpStatus.CANCELLED
            follow_up.cancelled_at = datetime.now(UTC)
            follow_up.cancelled_reason = MEMBER_REVOKED_REASON
            return DispatchOutcome(follow_up, FollowUpStatus.CANCELLED, MEMBER_REVOKED_REASON)

        if not await EntitlementService(
            self._session,
            tenant_id=self._tenant_id,
            default_plan_code=(
                self._settings.default_plan_code if self._settings is not None else None
            ),
        ).channel_in_plan(conversation.channel):
            # ENT-16: nothing automated runs on a channel the plan in force
            # does not include. Terminal, like every policy refusal here.
            return self._skip(follow_up, CHANNEL_NOT_IN_PLAN_DETAIL)

        if not await accepts_marketing(
            self._session, conversation.contact_id, conversation.channel, tenant_id=self._tenant_id
        ):
            # Re-read here rather than trusted from scheduling, exactly as the
            # campaign sweep does: somebody who says STOP after the nudge was
            # scheduled must not receive it (MSG-06) - on this conversation's
            # channel, where the nudge would go (ENT-19).
            return self._skip(
                follow_up,
                "The customer has opted out of automated messages.",
            )

        try:
            channel_policy = self._channels.policy_for(conversation.channel)
        except ChannelPausedError:
            # Paused deliberately (OMNI-031): nothing is staged, no attempt is
            # spent, and the nudge waits for the channel to come back.
            return self._defer(
                follow_up,
                datetime.now(UTC) + PAUSED_RECHECK,
                detail="The channel is paused.",
            )
        except ChannelUnavailableError:
            return self._skip(follow_up, "Wasla cannot operate this conversation's channel.")
        decision = channel_policy.follow_up(
            conversation.last_inbound_at,
            has_text=bool(follow_up.body),
            has_template=follow_up.has_template,
            now=datetime.now(UTC),
        )

        def link(message: Message) -> None:
            """Name the send on this row, inside the transaction that commits it.

            So that a worker which dies between the commit and Meta's answer
            leaves a follow-up that says "a message was staged for me" rather
            than one that looks untouched and gets sent again (ADR-093).
            """
            follow_up.message_id = message.id

        if decision.action is FollowUpAction.FREE_TEXT and follow_up.body:
            send = messaging.send_text(
                conversation_id=conversation.id,
                body=follow_up.body,
                link=link,
                # A nudge carries no `sent_by_id`, which made it
                # indistinguishable from an AI reply in the transcript
                # (MSG-16).
                origin=MessageOrigin.FOLLOW_UP,
            )
        elif decision.action is FollowUpAction.TEMPLATE:
            # Checked again here, not only at scheduling. Meta pauses a template
            # that draws complaints without warning, and hours can pass between
            # the two moments; sending one it has since withdrawn is the thing
            # that costs a workspace its number.
            refusal = await template_refusal(
                self._session,
                tenant_id=self._tenant_id,
                name=str(follow_up.template_name),
                language=str(follow_up.template_language),
            )
            if refusal is not None:
                return self._skip(follow_up, refusal)
            now = datetime.now(UTC)
            if not channel_policy.standard_window_open(conversation.last_inbound_at, now=now):
                # The business writing first again, to somebody whose window
                # closed: the workspace's quiet hours bind it as they bind a
                # campaign (FQH-01), with the same minute of lead so a send
                # decided at 21:59:59 does not reach Meta inside the window. A
                # wait, not a failure: no attempt is spent (FQH-04).
                quiet = await self._quiet_hours()
                if quiet.closed_to_sends(now):
                    await record_follow_up_defer(FollowUpDeferReason.QUIET_HOURS.value)
                    return self._defer(
                        follow_up,
                        quiet.reopens_after(now),
                        detail="Quiet hours.",
                        reason=FollowUpDeferReason.QUIET_HOURS,
                    )
            components = follow_up.template_components
            if follow_up.header_media_id is not None:
                # Its header file, uploaded to Meta once per (file, connection)
                # and reused while fresh (HMT-03). Deleting the file is refused
                # while this follow-up waits, so it is here.
                headers = header_media(
                    self._session,
                    tenant_id=self._tenant_id,
                    settings=self._settings,
                    storage=self._storage,
                )
                asset = await headers.resolve(
                    template_name=str(follow_up.template_name),
                    language=str(follow_up.template_language),
                    components=components,
                    header_media_id=follow_up.header_media_id,
                )
                if asset is not None:
                    provider_media_id = await headers.provider_media_id(
                        asset,
                        connection_id=conversation.account_id,
                        upload=messaging.upload_header_file,
                        origin="follow_up",
                    )
                    components = headers.components_with_header(
                        components, asset, provider_media_id
                    )
            # Valid in or out of the window. Preferred outside it because it is
            # the only thing Meta will accept there.
            send = messaging.send_template(
                conversation_id=conversation.id,
                name=str(follow_up.template_name),
                language=str(follow_up.template_language),
                components=components,
                link=link,
                origin=MessageOrigin.FOLLOW_UP,
            )
        else:
            # The channel's policy says nothing may be sent now: on WhatsApp, a
            # template-only nudge whose template is gone, or a closed window
            # with no template configured.
            return self._skip(follow_up, decision.reason or "The follow-up cannot be sent now.")

        try:
            message = await send
        except PortfolioLimitReachedError as error:
            # Meta's portfolio limit is used at 100 % (FLIM-01): refused under
            # the portfolio's lock before anything was staged, so this nudge
            # waits for the moment somebody leaves the moving 24 hours. No
            # attempt is spent and the time asked for is kept.
            resumes_at = error.resumes_at
            await record_follow_up_defer(FollowUpDeferReason.PORTFOLIO_LIMIT.value)
            return await self._settle(
                follow_up,
                claim,
                lambda row: self._defer(
                    row,
                    resumes_at,
                    detail="Meta's messaging limit is reached for now.",
                    reason=FollowUpDeferReason.PORTFOLIO_LIMIT,
                ),
            )
        except ProviderConnectionRefusedError:
            # Let out rather than recorded against this nudge. The number's
            # credential - or the connection itself (OMNI-035) - is refused, so
            # every other follow-up queued for this workspace fails the same
            # way; the worker stops sweeping them for the rest of the pass
            # instead of discovering it one at a time (MSG-18).
            raise
        except ConnectionThrottledError as error:
            # The number's shared allowance is spent (ADR-123), or the provider
            # throttled it (OMNI-035): nothing reached the customer either way,
            # so this is a wait, not a failed attempt.
            retry_at = error.retry_at
            return await self._settle(follow_up, claim, lambda row: self._defer(row, retry_at))
        except PolicyRefusalError as error:
            # The channel's policy refused it - a body over its limit, a window
            # with no way out. Deterministic, refused before anything was
            # staged, and no retry would change it: terminal (OMNI-039).
            refusal = str(error)
            return await self._settle(follow_up, claim, lambda row: self._skip(row, refusal))
        except (ExternalServiceError, RateLimitedError, ValidationError) as error:
            detail = str(error)
            return await self._settle(follow_up, claim, lambda row: self._fail(row, detail))

        return await self._settle(
            follow_up,
            claim,
            lambda row: self._record_sent(
                row, message, used_template=decision.action is FollowUpAction.TEMPLATE
            ),
        )

    async def prepare_step(self, step: FollowUp) -> StepPreparation:
        """The first of a step's three parts: decide, charge and read - then commit (FUS-04).

        Every stop rule, the serving, the plan, the channel and the window are
        asked again; a step that fails one ends here, skipped or cancelled, and
        costs nothing. One that passes takes one AI turn from the workspace's
        allowance - refused at the allowance: skipped `allowance_exhausted`, no
        model call - and is charged it now, because the model is called next
        whatever it answers (FUS-07). Everything the call needs is read here, so
        the caller can commit and call the model with no transaction open.
        """
        sequences = SequenceService(
            self._session, tenant_id=self._tenant_id, channels=self._channels
        )
        if not await self._workspace_is_served():
            return StepPreparation(
                outcome=await self._skip_step(
                    step,
                    sequences,
                    SequenceSkipReason.NOT_SERVED,
                    "The workspace was not being served when the follow-up came due.",
                )
            )
        conversation = await lock_conversation(
            self._session, step.conversation_id, share=True, tenant_id=self._tenant_id
        )
        early = await self._step_refusal(step, sequences, conversation)
        if early is not None:
            return StepPreparation(outcome=early)
        if not await EntitlementService(
            self._session,
            tenant_id=self._tenant_id,
            default_plan_code=(
                self._settings.default_plan_code if self._settings is not None else None
            ),
        ).channel_in_plan(conversation.channel):
            return StepPreparation(
                outcome=await self._skip_step(
                    step,
                    sequences,
                    SequenceSkipReason.CHANNEL_UNAVAILABLE,
                    CHANNEL_NOT_IN_PLAN_DETAIL,
                )
            )
        try:
            self._channels.policy_for(conversation.channel)
        except ChannelPausedError:
            return StepPreparation(
                outcome=self._defer(
                    step, datetime.now(UTC) + PAUSED_RECHECK, detail="The channel is paused."
                )
            )
        except ChannelUnavailableError:
            return StepPreparation(
                outcome=await self._skip_step(
                    step,
                    sequences,
                    SequenceSkipReason.CHANNEL_UNAVAILABLE,
                    "Wasla cannot operate this conversation's channel.",
                )
            )
        agent = await answering_agent(self._session, tenant_id=self._tenant_id)
        if agent is None:
            return StepPreparation(
                outcome=await self._skip_step(
                    step,
                    sequences,
                    SequenceSkipReason.AI_UNAVAILABLE,
                    "No agent is answering in this workspace.",
                )
            )
        entitlements = EntitlementService(
            self._session,
            tenant_id=self._tenant_id,
            default_plan_code=(
                self._settings.default_plan_code if self._settings is not None else None
            ),
        )
        if not (await entitlements.hold_ai_turn()).allowed:
            return StepPreparation(
                outcome=await self._skip_step(
                    step,
                    sequences,
                    SequenceSkipReason.ALLOWANCE_EXHAUSTED,
                    "The workspace's AI allowance is used up.",
                )
            )
        # One AI turn, charged as the model is about to be called (FUS-07):
        # under the allowance lock `hold_ai_turn` took, so the next decision
        # counts it. Named by the step, not an agent turn - a follow-up step is
        # not an answer to a customer message (ADR-131 as amended by ADR-151).
        UsageRecorder(self._session, tenant_id=self._tenant_id).record(
            UsageEventType.AI_TURN,
            meta={
                "follow_up_id": str(step.id),
                "conversation_id": str(conversation.id),
            },
            channel=conversation.channel,
            connection_id=conversation.account_id,
        )
        settings = await sequences.settings()
        index = int(step.step_index or 1)
        guidance = settings.steps[index - 1].guidance if index <= len(settings.steps) else None
        history = await conversation_messages(
            self._session,
            conversation_id=conversation.id,
            limit=agent.memory_message_limit * 3,
            tenant_id=self._tenant_id,
        )
        window = build_window(
            history,
            message_limit=agent.memory_message_limit,
            token_budget=agent.memory_token_budget,
        )
        since = datetime.now(UTC) - (conversation.last_inbound_at or datetime.now(UTC))
        request = StepRequest(
            model=agent.model,
            instructions=step_instructions(
                persona=agent.system_prompt,
                step_index=index,
                steps_total=len(settings.steps),
                guidance=guidance,
                since_customer=since,
                channel=conversation.channel.value,
            ),
            turns=tuple(window.turns),
        )
        return StepPreparation(request=request)

    async def finish_step(
        self,
        step: FollowUp,
        claim: uuid.UUID | None,
        answer: StepAnswer | None,
        messaging: MessagingService,
    ) -> DispatchOutcome:
        """The third part: the model's answer, sent or not - if the row is still this claim's.

        The caller re-took the row by its claim token, so a reply, a takeover or
        a restart during the call has already discarded the text. The stop rules
        and the window are asked once more: minutes passed. `answer` None is a
        model that failed twice: skipped `ai_unavailable`. A skip ends the run.
        The text must pass the channel's guardrails as an agent reply does.
        """
        sequences = SequenceService(
            self._session, tenant_id=self._tenant_id, channels=self._channels
        )
        conversation = await lock_conversation(
            self._session, step.conversation_id, share=True, tenant_id=self._tenant_id
        )
        refusal = await self._step_refusal(step, sequences, conversation)
        if refusal is not None:
            return refusal
        if answer is None:
            return await self._skip_step(
                step,
                sequences,
                SequenceSkipReason.AI_UNAVAILABLE,
                "The AI could not write this follow-up.",
            )
        if answer.action == "skip":
            reason = answer.reason or SequenceSkipReason.OTHER
            return await self._skip_step(
                step, sequences, reason, f"The AI decided not to follow up ({reason.value})."
            )
        text = guarded_step_text(answer.text, conversation=conversation, channels=self._channels)
        if text is None:
            return await self._skip_step(
                step,
                sequences,
                SequenceSkipReason.GUARDRAIL,
                "The AI's text did not pass the reply guardrails.",
            )
        step.body = text

        def link(message: Message) -> None:
            step.message_id = message.id

        try:
            message = await messaging.send_text(
                conversation_id=conversation.id,
                body=text,
                link=link,
                origin=MessageOrigin.FOLLOW_UP,
            )
        except ProviderConnectionRefusedError:
            raise
        except ConnectionThrottledError as error:
            retry_at = error.retry_at
            return await self._settle(step, claim, lambda row: self._defer(row, retry_at))
        except PolicyRefusalError as error:
            refusal_text = str(error)
            return await self._settle(step, claim, lambda row: self._skip(row, refusal_text))
        except (ExternalServiceError, RateLimitedError, ValidationError) as error:
            detail = str(error)
            return await self._settle(step, claim, lambda row: self._fail(row, detail))

        outcome = await self._settle(
            step, claim, lambda row: self._record_sent(row, message, used_template=False)
        )
        if outcome.status is FollowUpStatus.SENT:
            await record_follow_up_step("sent")
            await sequences.after_step_sent(
                outcome.follow_up, sent_at=outcome.follow_up.sent_at or datetime.now(UTC)
            )
        elif outcome.status in (FollowUpStatus.FAILED, FollowUpStatus.SKIPPED):
            await sequences.end_run(outcome.follow_up, SequenceEndReason.FAILED)
        return outcome

    async def _step_refusal(
        self,
        step: FollowUp,
        sequences: SequenceService,
        conversation: Conversation,
    ) -> DispatchOutcome | None:
        """The stop rules, the settings and the window, asked of a due step (FUS-05, FUS-06)."""
        stopped = await sequences.stopped(conversation)
        if stopped is not None:
            return await self._skip_step(
                step, sequences, SequenceSkipReason(stopped.value), "A stop rule holds."
            )
        if not (await sequences.settings()).covers(conversation.channel):
            await sequences.cancel_step(step, SequenceEndReason.SETTINGS_CHANGED)
            return DispatchOutcome(step, FollowUpStatus.CANCELLED, "settings_changed")
        window_end = sequences.window_end(conversation)
        if window_end is None or datetime.now(UTC) > window_end:
            return await self._skip_step(
                step,
                sequences,
                SequenceSkipReason.WINDOW_CLOSED,
                "The customer's window was about to close.",
            )
        return None

    async def _skip_step(
        self,
        step: FollowUp,
        sequences: SequenceService,
        reason: SequenceSkipReason,
        detail: str,
    ) -> DispatchOutcome:
        """A step that came due and was not sent: skipped with its reason; the run ends."""
        outcome = self._skip(step, detail)
        step.skip_reason = reason.value
        await sequences.end_run(step, end_reason_for(reason))
        await record_follow_up_step("skipped", reason.value)
        return outcome

    async def _settle(
        self,
        follow_up: FollowUp,
        claim: uuid.UUID | None,
        outcome: Callable[[FollowUp], DispatchOutcome],
    ) -> DispatchOutcome:
        """Write what the send came to, if this row is still the one that was claimed.

        The send commits its intent before Meta is asked, which ends the lock
        the re-take held, so the outcome lands in a later transaction. Nothing
        but this dispatch may change a row whose send is committed - cancel and
        reschedule refuse one - but a lease that ran out while Meta was slow
        can have handed it to another worker, and the outcome is then that
        worker's to write. Proved under a fresh lock before anything is written.
        """
        current = await self._follow_ups.reacquire(follow_up.id, claim)
        if current is None:
            logger.warning(
                "follow_up.claim_lost",
                extra={"event": "follow_up.claim_lost", "follow_up_id": str(follow_up.id)},
            )
            return DispatchOutcome(follow_up, follow_up.status, "The claim was lost.")
        return outcome(current)

    async def _creator_is_member(self, follow_up: FollowUp) -> bool:
        """Whether the colleague who scheduled this is still in the workspace.

        A reminder with no recorded creator - one written before attribution
        existed, or whose account row is gone - has nobody to have left, and
        belongs to the workspace.
        """
        if follow_up.created_by_id is None:
            return True
        return (
            await find_active_membership(
                self._session, follow_up.created_by_id, tenant_id=self._tenant_id
            )
            is not None
        )

    def _record_sent(
        self,
        follow_up: FollowUp,
        message: Message,
        *,
        used_template: bool,
    ) -> DispatchOutcome:
        if message.delivery_uncertain:
            # Meta did not answer, and there is no way to ask what it did with
            # the request. Terminal rather than retried: a nudge nobody is sure
            # about is not worth risking a second copy of (ADR-093).
            return self._abandon(
                follow_up,
                "WhatsApp did not confirm this message, so it was not sent again.",
            )

        if message.status is MessageStatus.FAILED:
            # The messaging service records a rejected send rather than raising,
            # so the failure arrives as a row state.
            return self._fail(follow_up, message.failure_reason or "The message was rejected.")

        follow_up.release_claim()
        follow_up.status = FollowUpStatus.SENT
        follow_up.sent_at = datetime.now(UTC)
        follow_up.message_id = message.id
        follow_up.last_error = None
        logger.info(
            "follow_up.sent",
            extra={
                "follow_up_id": str(follow_up.id),
                "conversation_id": str(follow_up.conversation_id),
                "used_template": used_template,
            },
        )
        return DispatchOutcome(follow_up, FollowUpStatus.SENT)

    async def _quiet_hours(self) -> QuietHours:
        """The workspace's quiet hours as its row holds them now, in its zone."""
        row = (
            await self._session.execute(
                select(
                    Tenant.campaign_quiet_hours_enabled,
                    Tenant.campaign_quiet_hours_start,
                    Tenant.campaign_quiet_hours_end,
                    Tenant.timezone,
                ).where(Tenant.id == self._tenant_id)
            )
        ).one()
        return QuietHours(enabled=row[0], start=row[1], end=row[2], timezone=row[3])

    async def _workspace_is_served(self) -> bool:
        """Whether this workspace is still one Wasla sends for.

        Columns rather than the mapped row, for the reason `app.workflows.agent_turn.lifecycle`
        gives: the tenant may already be in this session's identity map with the
        attributes it was loaded with, and what this needs is the row as it is
        now. Suspension and soft deletion both stop service; retention decides
        when a deleted workspace's data is erased, not whether it is served in
        the meantime.
        """
        # The one definition every automated sender asks (CMP-02): campaigns
        # are gated on exactly this predicate.
        return await workspace_is_served(self._session, self._tenant_id)

    def _skip(self, follow_up: FollowUp, detail: str) -> DispatchOutcome:
        """Record a follow-up that policy forbade sending.

        Terminal on purpose. The service window does not reopen by itself, so a
        retry would be a message that can never legally go out.
        """
        follow_up.release_claim()
        follow_up.status = FollowUpStatus.SKIPPED
        follow_up.last_error = detail[:500]
        logger.info(
            "follow_up.skipped",
            extra={"follow_up_id": str(follow_up.id), "detail": detail},
        )
        return DispatchOutcome(follow_up, FollowUpStatus.SKIPPED, detail)

    def _abandon(self, follow_up: FollowUp, detail: str) -> DispatchOutcome:
        """A send whose outcome nobody can determine. Terminal, and never retried.

        Kept apart from `_fail`, which is for attempts that provably delivered
        nothing and may be tried again, and from `_skip`, which is for sends
        policy forbade. This one records that a message may be on somebody's
        phone - the row names it - and that Wasla declined to send another
        (ADR-093).
        """
        follow_up.release_claim()
        follow_up.attempts += 1
        follow_up.status = FollowUpStatus.FAILED
        follow_up.last_error = detail[:500]
        logger.warning(
            "follow_up.delivery_uncertain",
            extra={
                "event": "follow_up.delivery_uncertain",
                "follow_up_id": str(follow_up.id),
            },
        )
        return DispatchOutcome(follow_up, FollowUpStatus.FAILED, detail)

    def _fail(self, follow_up: FollowUp, detail: str) -> DispatchOutcome:
        """Record an attempt that broke, leaving it retryable until it is not.

        Kept pending while attempts remain, because the causes here — a network
        blip, a rate limit — are usually temporary. Once exhausted it becomes
        `FAILED` and stops, so a permanently broken follow-up is not retried
        forever against a customer who might eventually receive all of them.
        """
        # Released whatever happens next: a retry is claimed afresh when its
        # backoff elapses, and a final failure holds no claim at all.
        follow_up.release_claim()
        follow_up.attempts += 1
        follow_up.last_error = detail[:500]
        # The message this attempt staged, if it staged one, is a finished
        # undelivered send. Unlinking it keeps the invariant the guard in
        # `dispatch` reads: a pending follow-up naming a message is one whose
        # send nobody could resolve.
        follow_up.message_id = None

        if follow_up.is_exhausted:
            follow_up.status = FollowUpStatus.FAILED
            logger.warning(
                "follow_up.failed",
                extra={"follow_up_id": str(follow_up.id), "attempts": follow_up.attempts},
            )
            return DispatchOutcome(follow_up, FollowUpStatus.FAILED, detail)

        # Pushed out rather than retried immediately: the next sweep would
        # otherwise pick it straight back up and burn the attempts in seconds.
        follow_up.scheduled_at = datetime.now(UTC) + _backoff(follow_up.attempts)
        logger.info(
            "follow_up.retry_scheduled",
            extra={"follow_up_id": str(follow_up.id), "attempts": follow_up.attempts},
        )
        return DispatchOutcome(follow_up, FollowUpStatus.PENDING, detail)

    def _defer(
        self,
        follow_up: FollowUp,
        until: datetime,
        *,
        detail: str = "The number's sending allowance is spent.",
        reason: FollowUpDeferReason | None = None,
    ) -> DispatchOutcome:
        """Wait for the allowance (ADR-123), a paused channel, Meta's limit or the morning.

        Nothing reached the customer - the allowance, the pause and the limit
        refuse before a message exists, and a provider throttle is recorded
        undelivered - so this nudge is exactly as it was, only later, and any
        message an attempt staged is unlinked as the finished undelivered send
        it is. No attempt is spent, and `requested_at` is never touched: only
        `scheduled_at` moves (FQH-04). A wait with a reason the API shows
        (`portfolio_limit`, `quiet_hours`) is recorded, in order.
        """
        follow_up.release_claim()
        follow_up.message_id = None
        follow_up.scheduled_at = until
        if reason is not None:
            follow_up.deferred_reason = reason.value
            history = list(follow_up.deferrals or [])
            history.append(
                {
                    "reason": reason.value,
                    "until": until.isoformat(),
                    "at": datetime.now(UTC).isoformat(),
                }
            )
            follow_up.deferrals = history[-MAX_DEFERRALS:]
        logger.info(
            "follow_up.deferred",
            extra={"follow_up_id": str(follow_up.id), "detail": detail},
        )
        return DispatchOutcome(follow_up, FollowUpStatus.PENDING, detail)


#: Something that looks like a credential: never in a message to a customer.
_SECRET = re.compile(r"(sk-[A-Za-z0-9]{8,}|Bearer\s+[A-Za-z0-9._-]{8,}|EAA[A-Za-z0-9]{20,})")
#: A run of digits long enough to be somebody's phone number.
_PHONE = re.compile(r"\+?\d[\d\s-]{8,}\d")


def guarded_step_text(
    text: str, *, conversation: Conversation, channels: ChannelRegistry
) -> str | None:
    """The step's text if it passes the reply guardrails; None if it does not (FUS-04).

    Empty, over the channel's text limit (in its own unit - a step is never
    shortened, it is skipped), carrying something shaped like a credential,
    or carrying a phone number: none of them is sent. The guard does not
    translate.
    """
    body = text.strip()
    if not body:
        return None
    try:
        capabilities = channels.policy_for(conversation.channel).capabilities
    except ChannelUnavailableError:
        return None
    if text_length(body, capabilities.text_unit) > capabilities.text_limit:
        return None
    if _SECRET.search(body) or _PHONE.search(body):
        return None
    return body


def _backoff(attempts: int) -> timedelta:
    """How long to wait before trying again. Doubles, bounded by MAX_ATTEMPTS."""
    return timedelta(minutes=5 * (2 ** (attempts - 1)))


__all__ = ["DispatchOutcome", "FollowUpSending", "StepPreparation", "guarded_step_text"]
