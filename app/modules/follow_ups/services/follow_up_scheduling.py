"""Reading the follow-ups of a workspace, and scheduling one.

A follow-up is a promise to say something later unless the customer speaks
first.

**One pending nudge per conversation.** Scheduling again while one waits
reschedules it. An agent that decides to follow up on every turn would otherwise
queue five messages at one person, and each of those is a real notification on a
real phone.

Everything that can be refused is refused here, while a person - or the model -
is present to fix it. `follow_up_sending` asks again at the due moment.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.channels.gateway.policy import (
    OutOfWindow,
    require_sendable_text,
)
from app.modules.channels.gateway.registry import (
    ChannelPausedError,
    ChannelRegistry,
    ChannelUnavailableError,
    default_registry,
)
from app.modules.conversations.public import (
    Conversation,
    ConversationMode,
    ConversationStatus,
    require_conversation,
)
from app.modules.follow_ups.models.follow_up import (
    DISPATCH_IN_PROGRESS,
    MAX_BODY_LENGTH,
    FollowUp,
    FollowUpStatus,
    bounded_reason,
)
from app.modules.follow_ups.repository import FollowUpRepository
from app.modules.follow_ups.services.follow_up_message_checks import header_media, template_refusal
from app.modules.follow_ups.services.follow_up_sequences import SequenceService
from app.modules.leads.public import ActorKind, find_lead
from app.shared.config.settings import Settings
from app.shared.database.pagination import Cursor, Page, paginate
from app.shared.exceptions import (
    ConflictError,
    NotFoundError,
    ValidationError,
)
from app.shared.observability.logging import get_logger
from app.shared.storage.storage import MediaStorage

logger = get_logger(__name__)

# Bounds on how far ahead a follow-up may be scheduled. The lower bound stops a
# zero or negative delay turning into an immediate send that reads as a bug to
# the customer; the upper bound stops a model's stray number parking a message
# years away where nobody will ever see it waiting.
MIN_DELAY: Final = timedelta(minutes=1)
MAX_DELAY: Final = timedelta(days=30)
DEFAULT_DELAY: Final = timedelta(minutes=30)

#: The words a model reads when it asks for a follow-up the workspace sends by
#: itself (FUS-03).
SEQUENCES_AUTOMATIC: Final = (
    "Follow-ups are automatic in this workspace: Wasla sends the owner's reminders "
    "by itself. Do not schedule one."
)


@dataclass(frozen=True, slots=True)
class _Intention:
    """What a caller wants the conversation's one pending nudge to say.

    Extracted so that creating a row and rescheduling the row somebody else
    created apply the same fields. The race path does both, and two hand-written
    copies of "what a follow-up is" would drift.
    """

    scheduled_at: datetime
    body: str | None
    template_name: str | None
    template_language: str | None
    template_components: list[dict[str, Any]] | None
    reason: str | None
    created_by_id: uuid.UUID | None
    created_by_kind: ActorKind
    header_media_id: uuid.UUID | None = None


class FollowUpScheduling:
    """Reads and schedules one workspace's follow-ups."""

    def __init__(
        self,
        *,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        settings: Settings | None = None,
        channels: ChannelRegistry | None = None,
        storage: MediaStorage | None = None,
    ) -> None:
        """Scheduling touches no external service, so only the rows are required."""
        self._session = session
        self._tenant_id = tenant_id
        self._settings = settings
        # Where a follow-up template's header file is read from (HMT-03).
        self._storage = storage
        # Whether a follow-up could be sent is its conversation's channel's rule
        # (OMNI-008), not a WhatsApp window written into this service.
        self._channels = channels or default_registry()
        self._follow_ups = FollowUpRepository(session, tenant_id=tenant_id)

    async def get(self, follow_up_id: uuid.UUID) -> FollowUp:
        return await self._follow_ups.require_by_id(follow_up_id)

    async def list_follow_ups(
        self,
        *,
        statuses: tuple[FollowUpStatus, ...] = (),
        conversation_id: uuid.UUID | None = None,
        lead_id: uuid.UUID | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> Page[FollowUp]:
        after = Cursor.decode(cursor) if cursor else None
        rows = await self._follow_ups.list_follow_ups(
            statuses=statuses,
            conversation_id=conversation_id,
            lead_id=lead_id,
            limit=limit,
            after=after,
        )
        return paginate(
            rows,
            limit=limit,
            key=lambda row: Cursor(sort_value=row.scheduled_at, id=row.id),
        )

    async def schedule(
        self,
        *,
        conversation_id: uuid.UUID,
        delay: timedelta | None = None,
        scheduled_at: datetime | None = None,
        body: str | None = None,
        template_name: str | None = None,
        template_language: str | None = None,
        template_components: list[dict[str, Any]] | None = None,
        reason: str | None = None,
        lead_id: uuid.UUID | None = None,
        created_by_id: uuid.UUID | None = None,
        created_by_kind: ActorKind = ActorKind.USER,
        header_media_id: uuid.UUID | None = None,
    ) -> FollowUp:
        """Schedule a nudge, or reschedule the one already waiting.

        Rescheduling rather than refusing is the useful behaviour: the second
        call carries newer information than the first, and a customer who said
        "next week" after saying "tomorrow" should be followed up next week.
        """
        conversation = await require_conversation(
            self._session,
            conversation_id,
            # Read as the database holds it now, not as the turn loaded it
            # before the inference (TOOL-21). The takeover this guards against
            # is one that happened while the model was composing.
            populate_existing=True,
            tenant_id=self._tenant_id,
        )
        if conversation.status is ConversationStatus.CLOSED:
            raise ValidationError("This conversation is closed.")

        if conversation.mode is ConversationMode.HUMAN and created_by_kind is ActorKind.AGENT:
            # **Handing a conversation to a person stops the AI** (TOOL-06,
            # PD-TOOLS-01). This had no guard at all: an agent could plant a
            # nudge on a conversation a colleague had just taken over - and
            # could do it in the same model response as the handoff that was
            # supposed to cancel the nudges, moments after `set_mode` had
            # cancelled the ones that existed. `dispatch` would skip it while
            # the conversation stayed human, but the row waited, and handing the
            # conversation back to the AI released it.
            #
            # Only an agent is refused. A colleague scheduling a follow-up on a
            # conversation they own is the ordinary way to use the feature, and
            # it is sent (PD-CRM-1).
            raise ConflictError("This conversation is handled by a colleague.")

        sequences = SequenceService(self._session, tenant_id=self._tenant_id)
        if created_by_kind is ActorKind.AGENT and await sequences.covers(conversation):
            # The slot belongs to the workspace's reminders (FUS-03). The tool
            # is not offered here; a call that arrives anyway is refused in
            # words the model can read.
            raise ValidationError(SEQUENCES_AUTOMATIC)

        if lead_id is not None:
            await self._require_lead_of(lead_id, contact_id=conversation.contact_id)

        when = self._resolve_time(delay=delay, scheduled_at=scheduled_at)
        text = _validated_body(body)
        name, language = _validated_template(template_name, template_language)

        if text is None and name is None:
            raise ValidationError(
                "A follow-up needs a message to send, an approved template, or both."
            )

        # Judged against the channel it will be sent on, now, while a person
        # (or the model) is present to fix it - not refused hours later
        # against nobody (OMNI-039).
        self._require_sendable_on_channel(conversation, text=text, template=name, when=when)

        if name is not None:
            refusal = await template_refusal(
                self._session, tenant_id=self._tenant_id, name=name, language=str(language)
            )
            if refusal is not None:
                # Refused now rather than at the due moment. Scheduling is where
                # a person is present to fix it; the send happens hours later
                # against nobody.
                raise ValidationError(refusal)
            # Its header file, checked now while a person is present (HMT-03).
            await header_media(
                self._session,
                tenant_id=self._tenant_id,
                settings=self._settings,
                storage=self._storage,
            ).resolve(
                template_name=name,
                language=str(language),
                components=template_components,
                header_media_id=header_media_id,
            )
        elif header_media_id is not None:
            raise ValidationError("A header file goes with a template.")

        intention = _Intention(
            scheduled_at=when,
            body=text,
            template_name=name,
            template_language=language,
            template_components=template_components,
            header_media_id=header_media_id,
            reason=bounded_reason(reason),
            created_by_id=created_by_id,
            created_by_kind=created_by_kind,
        )

        existing = await self._follow_ups.get_pending_for_conversation(
            conversation_id,
            for_update=True,
        )
        if existing is not None and existing.is_sequence_step and not existing.is_in_flight:
            # A person's one-off replaces the waiting step and ends the run
            # (FUS-03): the slot is theirs now, and the row stays the step it was.
            existing.claim_token = None
            existing.claimed_until = None
            existing.status = FollowUpStatus.CANCELLED
            existing.cancelled_at = datetime.now(UTC)
            existing.cancelled_reason = "replaced_by_person"
            await sequences.replaced_by_person(conversation_id)
            await self._session.flush()
            existing = None
        if existing is not None:
            return self._reschedule(existing, intention)

        created = await self._create_pending(
            conversation_id=conversation_id,
            intention=intention,
            lead_id=lead_id,
        )
        if created is not None:
            return created

        # Another turn of this conversation scheduled one between the read above
        # and the insert (TOOL-02). Its row is the pending follow-up now, and
        # this call carries the newer intention, so the contract is the same one
        # rescheduling has always had: the later decision wins.
        winner = await self._follow_ups.get_pending_for_conversation(
            conversation_id,
            for_update=True,
        )
        if winner is None:  # pragma: no cover - the index says this cannot happen
            raise ConflictError("A follow-up for this conversation could not be resolved.")
        return self._reschedule(winner, intention)

    async def _require_lead_of(self, lead_id: uuid.UUID, *, contact_id: uuid.UUID) -> None:
        """The lead a follow-up names must be this workspace's, and this customer's.

        Resolved through the workspace's own repository (CRM-01). The id came
        from a request body and was stored verbatim: another workspace's lead
        was accepted with a 201, and an id naming nothing surfaced as a 409 -
        a cross-tenant reference plus an oracle for which lead ids exist. Both
        are now the same not-found, so the answer says nothing about any
        workspace but the caller's own.

        A lead of a *different customer in this workspace* is refused too
        (CRM-14). It is not a leak, so it says what is wrong - but a nudge to
        one customer filed against another's opportunity is a record that
        misleads everybody who reads the pipeline.
        """
        lead = await find_lead(self._session, lead_id, tenant_id=self._tenant_id)
        if lead is None:
            raise NotFoundError()
        if lead.contact_id != contact_id:
            raise ValidationError("That lead belongs to a different customer.")

    def _reschedule(self, follow_up: FollowUp, intention: _Intention) -> FollowUp:
        """Point the one pending nudge at what the caller wants now.

        The row arrives locked. If its send has already been committed it
        cannot be moved - the customer may have it - and the caller is told so
        rather than being told it moved (CRM-09). Otherwise the sweep's claim is
        cleared with the change, so a worker holding it finds nothing to send
        and the new time and text are what go out, at the new time.
        """
        if follow_up.is_in_flight:
            raise ConflictError(
                "This follow-up is being sent and can no longer be changed.",
                error_code=DISPATCH_IN_PROGRESS,
            )
        follow_up.release_claim()
        follow_up.scheduled_at = intention.scheduled_at
        # A new intention: the time asked for is this one, and no wait of the
        # old one carries over (FQH-04).
        follow_up.requested_at = intention.scheduled_at
        follow_up.deferred_reason = None
        follow_up.deferrals = None
        follow_up.body = intention.body
        follow_up.template_name = intention.template_name
        follow_up.template_language = intention.template_language
        follow_up.template_components = intention.template_components
        follow_up.header_media_id = intention.header_media_id
        follow_up.reason = intention.reason
        follow_up.created_by_id = intention.created_by_id
        follow_up.created_by_kind = intention.created_by_kind
        # Reset, because this is a fresh intention rather than a retry of
        # the old one.
        follow_up.attempts = 0
        follow_up.last_error = None
        logger.info(
            "follow_up.rescheduled",
            extra={
                "follow_up_id": str(follow_up.id),
                "conversation_id": str(follow_up.conversation_id),
            },
        )
        return follow_up

    async def _create_pending(
        self,
        *,
        conversation_id: uuid.UUID,
        intention: _Intention,
        lead_id: uuid.UUID | None,
    ) -> FollowUp | None:
        """Open the conversation's pending nudge, or None because somebody else did.

        **Inside a savepoint** (TOOL-02), for the same reason the lead tool's
        create is. Two turns of one conversation are ordinary - a customer
        writing twice in a few seconds produces two, deliberately not coalesced
        (AI-08) - and `uq_follow_ups_pending_conversation` lets exactly one
        insert win. The loser's `IntegrityError` used to escape the tool and
        abort the turn's whole transaction, so the second customer message was
        answered by silence. Rolled back to a savepoint, the session survives and
        the caller reschedules the winner's row.
        """
        try:
            async with self._session.begin_nested():
                follow_up = self._follow_ups.create(
                    conversation_id=conversation_id,
                    scheduled_at=intention.scheduled_at,
                    body=intention.body,
                    template_name=intention.template_name,
                    template_language=intention.template_language,
                    template_components=intention.template_components,
                    header_media_id=intention.header_media_id,
                    reason=intention.reason,
                    lead_id=lead_id,
                    created_by_id=intention.created_by_id,
                    created_by_kind=intention.created_by_kind,
                )
                # Flushed so the caller can read the generated id and the
                # timestamps. Without it a route serialising this row answers
                # 500: the primary key default and the server defaults are
                # applied at flush, and the request commits after the response
                # has already been built. It is also what makes the unique
                # index speak here rather than at the round's commit.
                await self._session.flush()
        except IntegrityError:
            logger.info(
                "follow_up.create_raced",
                extra={
                    "event": "follow_up.create_raced",
                    "conversation_id": str(conversation_id),
                },
            )
            return None

        logger.info(
            "follow_up.scheduled",
            extra={
                "conversation_id": str(conversation_id),
                "scheduled_at": intention.scheduled_at.isoformat(),
            },
        )
        return follow_up

    def _resolve_time(
        self,
        *,
        delay: timedelta | None,
        scheduled_at: datetime | None,
    ) -> datetime:
        """Turn a delay or an absolute time into a bounded absolute time.

        An absolute time must say which clock it is on (PD-CRM-9). A naive one
        used to be read as UTC, so a colleague in Cairo typing "09:00" had the
        nudge arrive three hours late in summer and two in winter, with
        nothing to say why (CRM-15). Refused rather than guessed: the only
        correct zone to assume is one this system does not know.
        """
        now = datetime.now(UTC)
        if scheduled_at is not None:
            if scheduled_at.tzinfo is None or scheduled_at.utcoffset() is None:
                raise ValidationError(
                    "A scheduled time must include its UTC offset, such as +02:00 or Z."
                )
            when = scheduled_at.astimezone(UTC)
        else:
            when = now + (delay if delay is not None else DEFAULT_DELAY)

        if when - now < MIN_DELAY:
            raise ValidationError(
                f"A follow-up must be at least {int(MIN_DELAY.total_seconds() // 60)} "
                "minute away."
            )
        if when - now > MAX_DELAY:
            raise ValidationError(f"A follow-up cannot be more than {MAX_DELAY.days} days away.")
        return when

    def _require_sendable_on_channel(
        self,
        conversation: Conversation,
        *,
        text: str | None,
        template: str | None,
        when: datetime,
    ) -> None:
        """Refuse a follow-up its conversation's channel could never deliver (OMNI-039).

        Three questions, each WhatsApp's answer until now: is the body within
        the channel's limit in the channel's own unit (Instagram counts bytes);
        does the channel have templates at all; and, on a channel with no
        automated way out of its window (a human-agent tag is a person's, not a
        follow-up's), will the window still be open when the nudge falls due.
        A paused channel is judged by its rules all the same - its follow-ups
        wait for it.
        """
        try:
            policy = self._channels.policy_for(conversation.channel)
        except ChannelPausedError:
            known = self._channels.known_policy(conversation.channel)
            if known is None:  # pragma: no cover - paused implies registered
                raise
            policy = known
        except ChannelUnavailableError:
            raise ValidationError("Wasla cannot operate this conversation's channel.") from None
        capabilities = policy.capabilities
        if text is not None:
            require_sendable_text(text, policy)
        if template is not None and not capabilities.templates:
            raise ValidationError(f"{policy.display_name} has no message templates.")
        if capabilities.out_of_window is not OutOfWindow.TEMPLATE and not (
            policy.standard_window_open(conversation.last_inbound_at, now=when)
        ):
            raise ValidationError(
                f"This follow-up would fall due after the {policy.display_name} reply window "
                "closes, and nothing automated may be sent after that. Schedule it sooner."
            )


def _validated_body(body: str | None) -> str | None:
    if body is None:
        return None
    text = body.strip()
    if not text:
        return None
    if len(text) > MAX_BODY_LENGTH:
        raise ValidationError(f"A follow-up message cannot exceed {MAX_BODY_LENGTH} characters.")
    return text


def _validated_template(name: str | None, language: str | None) -> tuple[str | None, str | None]:
    """A template needs both halves or neither.

    Only the shape is checked here: a name without a language would fail at
    Meta, after the send has already been attempted. Whether Meta has approved
    the template is a question for the registry, and the caller asks it
    separately because the answer needs the database.
    """
    clean_name = name.strip() if name else None
    clean_language = language.strip() if language else None

    if bool(clean_name) != bool(clean_language):
        raise ValidationError("A template needs both a name and a language.")
    return clean_name, clean_language


__all__ = ["DEFAULT_DELAY", "MAX_DELAY", "MIN_DELAY", "SEQUENCES_AUTOMATIC", "FollowUpScheduling"]
