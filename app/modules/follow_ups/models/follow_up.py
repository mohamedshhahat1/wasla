"""Scheduled nudges: a message to send later, unless the customer speaks first.

A follow-up is a durable row rather than a delayed job in Redis, and that is the
central decision here (ADR-022). It has to be cancellable by a person, visible in
an interface, auditable after the fact, and correct across a restart — all of
which want a table. Putting the schedule in Redis as well would create a second
source of truth that drifts from the first the moment one of them is written
without the other.

The row therefore carries everything the send needs: what to say inside the
service window, which approved template to use outside it, and why it was
scheduled at all.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any, Final

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.modules.follow_ups.models.follow_up_sequence import FollowUpOrigin, SequenceSkipReason
from app.modules.leads.models import ACTOR_KIND_TYPE, ActorKind
from app.shared.database.base import Base, TenantScopedMixin, TimestampMixin, UUIDPrimaryKeyMixin
from app.shared.database.enum_types import _enum_type

# A nudge that has been retried this often is not going to succeed. Kept low:
# each attempt is a message the customer might receive, so an over-eager retry
# is worse than giving up and leaving the row for someone to look at.
MAX_ATTEMPTS: Final = 3

MAX_BODY_LENGTH: Final = 4096
MAX_REASON_LENGTH: Final = 300

#: The `error_code` of a cancel or reschedule that reached a follow-up whose
#: send has already been committed. The message may be on the customer's phone,
#: so neither can be honoured - and neither may be reported as done (CRM-10).
DISPATCH_IN_PROGRESS: Final = "dispatch_in_progress"

#: `cancelled_reason` for the reminders of a colleague removed from the
#: workspace (PD-CRM-8).
MEMBER_REVOKED_REASON: Final = "member_revoked"


def bounded_reason(value: str | None) -> str | None:
    """A reason as its column holds it: trimmed, bounded, or nothing."""
    if value is None:
        return None
    text = value.strip()
    return text[:MAX_REASON_LENGTH] if text else None


class FollowUpStatus(StrEnum):
    """Where a scheduled nudge ended up.

    `SKIPPED` and `FAILED` are deliberately different. `FAILED` means the send
    was attempted and something broke — Meta rejected it, the network went away
    — and trying again may well work. `SKIPPED` means Wasla decided not to send:
    the service window had closed and no approved template was configured, so
    sending would have breached WhatsApp's rules. That is a policy outcome, not
    an error, and retrying it can never succeed. Collapsing the two would invite
    a retry loop against a wall.
    """

    PENDING = "pending"
    SENT = "sent"
    CANCELLED = "cancelled"
    FAILED = "failed"
    SKIPPED = "skipped"


# Statuses that are finished. A follow-up in one of these no longer occupies the
# "one pending nudge per conversation" slot.
TERMINAL_FOLLOW_UP_STATUSES: Final[frozenset[FollowUpStatus]] = frozenset(
    {
        FollowUpStatus.SENT,
        FollowUpStatus.CANCELLED,
        FollowUpStatus.FAILED,
        FollowUpStatus.SKIPPED,
    },
)

FOLLOW_UP_STATUS_TYPE = _enum_type(FollowUpStatus, name="follow_up_status")


class FollowUpDeferReason(StrEnum):
    """Why a due follow-up waits instead of being sent (FLIM-01, FQH-01).

    Neither is a failure: no attempt is spent and `requested_at` keeps the time
    that was asked for (FQH-04).
    """

    #: Meta's portfolio limit is used for now; it waits for `resumes_at`.
    PORTFOLIO_LIMIT = "portfolio_limit"
    #: A template follow-up - the business writing first again - inside the
    #: workspace's quiet hours; it waits for the morning.
    QUIET_HOURS = "quiet_hours"


#: The closed vocabulary of `skip_reason`, as SQL.
SKIP_REASONS_SQL: Final = ", ".join(f"'{reason.value}'" for reason in SequenceSkipReason)

#: How many waits a follow-up's `deferrals` keeps, oldest dropped first.
MAX_DEFERRALS: Final = 20


def _requested_default(context: Any) -> Any:
    """A row inserted without `requested_at` was asked for at its `scheduled_at`."""
    return context.get_current_parameters()["scheduled_at"]


class FollowUp(Base, UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin):
    """One scheduled message, waiting for its moment or for a reason not to send.

    At most one follow-up per conversation is `PENDING`, enforced by a partial
    unique index. An agent that decides to schedule a nudge on every turn would
    otherwise queue five of them at one customer; scheduling again while one is
    pending reschedules that row instead.

    `body` is used inside the 24-hour service window. `template_name` and
    `template_language` are used outside it, where Meta accepts approved
    templates only. A follow-up with neither usable option is `SKIPPED` rather
    than sent, which is the whole point of storing both.
    """

    __tablename__ = "follow_ups"
    # Restated, not inherited: see TenantScopedMixin.
    __table_args__ = (
        Index("ix_follow_ups_tenant_id", "tenant_id"),
        Index("ix_follow_ups_tenant_id_status", "tenant_id", "status"),
        Index("ix_follow_ups_conversation_id", "conversation_id"),
        Index("ix_follow_ups_lead_id", "lead_id"),
        # The SET NULL a deleted message fires (DB-002).
        Index(
            "ix_follow_ups_message_id",
            "message_id",
            postgresql_where=text("message_id IS NOT NULL"),
        ),
        Index("ix_follow_ups_tenant_id_created_at", "tenant_id", "created_at"),
        # The worker's only query: pending rows whose time has come, oldest
        # first. Partial, because everything else in the table is finished work
        # and scanning it would grow the sweep without bound as history piles up.
        Index(
            "ix_follow_ups_due",
            "scheduled_at",
            postgresql_where=text("status = 'pending'"),
        ),
        # One waiting nudge per conversation. Partial, so a conversation that has
        # already been followed up can be followed up again later.
        Index(
            "uq_follow_ups_pending_conversation",
            "conversation_id",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
        # The conversation and the lead a follow-up names belong to its own
        # workspace, and the database is what says so (ADR-100, CRM-01). The
        # lead key was a plain `lead_id -> leads.id`, and `POST /follow-ups`
        # stored another workspace's lead through it and answered 201 - the one
        # cross-tenant write the CRM audit found. `SET NULL (lead_id)` nulls
        # the reference alone when the lead goes, not the tenant beside it.
        ForeignKeyConstraint(
            ["tenant_id", "conversation_id"],
            ["conversations.tenant_id", "conversations.id"],
            name="fk_follow_ups_tenant_conversation",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "lead_id"],
            ["leads.tenant_id", "leads.id"],
            name="fk_follow_ups_tenant_lead",
            ondelete="SET NULL (lead_id)",
        ),
        CheckConstraint(
            "deferred_reason IS NULL OR deferred_reason IN ('portfolio_limit', 'quiet_hours')",
            name="deferred_reason_known",
        ),
        # A run's step names its run, its place and its anchor (FUS-02); a
        # one-off names none of them.
        CheckConstraint("origin IN ('one_off', 'sequence')", name="origin_known"),
        CheckConstraint(
            "(origin = 'sequence') = (sequence_run_id IS NOT NULL"
            " AND step_index IS NOT NULL AND anchor_at IS NOT NULL)",
            name="sequence_step_complete",
        ),
        CheckConstraint(
            f"skip_reason IS NULL OR skip_reason IN ({SKIP_REASONS_SQL})",
            name="skip_reason_known",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "sequence_run_id"],
            ["follow_up_sequence_runs.tenant_id", "follow_up_sequence_runs.id"],
            name="fk_follow_ups_tenant_sequence_run",
            ondelete="CASCADE",
        ),
        # The file a follow-up template is sent with (HMT-03): this
        # workspace's, and kept while the follow-up names it.
        ForeignKeyConstraint(
            ["tenant_id", "header_media_id"],
            ["campaign_header_media.tenant_id", "campaign_header_media.id"],
            name="fk_follow_ups_tenant_header_media",
            ondelete="RESTRICT",
        ),
        Index(
            "ix_follow_ups_header_media_id",
            "header_media_id",
            postgresql_where=text("header_media_id IS NOT NULL"),
        ),
        Index(
            "ix_follow_ups_sequence_run_id",
            "sequence_run_id",
            postgresql_where=text("sequence_run_id IS NOT NULL"),
        ),
    )

    conversation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    # Optional: a follow-up may be about an opportunity, or may simply be a
    # conversation nobody wants to drop. Nulled rather than cascaded if the lead
    # goes, because the nudge is still owed to the customer either way. When
    # set it is the lead of this conversation's own customer - checked by the
    # service, because the database would need the contact copied here to say
    # it (CRM-14).
    lead_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)

    scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # The time a person or the AI asked for (FQH-04). Set when the follow-up is
    # scheduled - or rescheduled, which is a new intention - and never moved
    # by a wait or a retry, which move `scheduled_at` only.
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_requested_default
    )
    # Why it waits now (`FollowUpDeferReason`), or null; and every wait in
    # order, `[{reason, until, at}]`, at most `MAX_DEFERRALS`.
    deferred_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    deferrals: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB, nullable=True)
    # `one_off` - a person's or the agent's - or `sequence`: a step of a run of
    # the workspace's reminders (FUS-02), written by the system at dispatch.
    origin: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=FollowUpOrigin.ONE_OFF.value,
        server_default=text("'one_off'"),
    )
    sequence_run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    # 1 for the first reminder.
    step_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The run's anchor: the outbound reply its timer counts from.
    anchor_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Why a run's step that came due was not sent (`SequenceSkipReason`); the
    # wording a colleague reads stays in `last_error`.
    skip_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[FollowUpStatus] = mapped_column(
        FOLLOW_UP_STATUS_TYPE,
        nullable=False,
        default=FollowUpStatus.PENDING,
    )

    # What to send inside the service window.
    body: Mapped[str | None] = mapped_column(Text, nullable=True)
    # What to send outside it. Free text until Phase 11 gives templates a
    # registry of their own; nothing here can confirm Meta has approved it.
    template_name: Mapped[str | None] = mapped_column(String(512), nullable=True)
    template_language: Mapped[str | None] = mapped_column(String(16), nullable=True)
    template_components: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSONB,
        nullable=True,
    )
    # The template's header file (HMT-03), uploaded to Meta at dispatch.
    header_media_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)

    # Why this was scheduled — "the customer said they would think about it".
    # Written for a colleague reading the conversation later, not for the model.
    reason: Mapped[str | None] = mapped_column(String(MAX_REASON_LENGTH), nullable=True)

    created_by_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_by_kind: Mapped[ActorKind] = mapped_column(
        ACTOR_KIND_TYPE,
        nullable=False,
        default=ActorKind.USER,
    )

    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)

    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancelled_reason: Mapped[str | None] = mapped_column(String(MAX_REASON_LENGTH), nullable=True)

    # The sweep's claim on this row, apart from when it is due (CRM-09, CRM-10).
    # The claim used to be `scheduled_at` pushed forward by a lease, which made
    # a colleague's reschedule indistinguishable from the lease: the sweep's
    # re-take could not tell "still mine" from "moved to Thursday", and sent
    # Thursday's text now. A worker may send only while the row still carries
    # the exact token it was claimed with; rescheduling or cancelling a row
    # clears the token, so a stale worker finds nothing to send.
    claim_token: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    claimed_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # The message actually sent, once there is one. Nulled rather than cascaded
    # so deleting a message cannot erase the record that a nudge went out.
    message_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("messages.id", ondelete="SET NULL"),
        nullable=True,
    )

    @property
    def is_pending(self) -> bool:
        return self.status is FollowUpStatus.PENDING

    @property
    def is_in_flight(self) -> bool:
        """Whether a send for this row has been committed and not yet resolved.

        A pending follow-up naming a message is one whose send intent committed
        before Meta was asked (ADR-093). From that moment the customer may
        receive it, so nothing may cancel or reschedule it: doing so would
        report "cancelled" about a message on somebody's phone (CRM-10).
        """
        return self.is_pending and self.message_id is not None

    @property
    def has_template(self) -> bool:
        """Whether this can be sent outside the service window at all."""
        return bool(self.template_name and self.template_language)

    @property
    def is_sequence_step(self) -> bool:
        return self.origin == FollowUpOrigin.SEQUENCE.value

    @property
    def is_exhausted(self) -> bool:
        return self.attempts >= MAX_ATTEMPTS

    def release_claim(self) -> None:
        """Take the sweep's claim off this row, so no worker holding it can send."""
        self.claim_token = None
        self.claimed_until = None
