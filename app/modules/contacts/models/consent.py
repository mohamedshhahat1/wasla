"""A person's marketing consent on one channel (ENT-19, ADR-131).

A customer who says STOP on WhatsApp has stopped WhatsApp marketing - from
every WhatsApp number of the workspace - and nothing else: the same person on
Instagram or Messenger is still reachable there until they say so there. So an
opt-out belongs to the pair (contact, channel), never to the contact alone and
never to one connection.

One row per contact and channel, created the first time either an opt-out or a
resume is recorded for that pair, and only ever through `app.modules.contacts.services.opt_out`:

- ``marketing_opt_out_at`` - when this person asked to stop on this channel; a
  timestamp, because "since when" is what a dispute turns on. Never moved
  forward by a second stop.
- ``opt_out_source`` / ``opt_out_via`` - who decided and by which evidence, the
  vocabulary every opt-out has always carried (OMNI-030, OMNI-046).
- ``resumed_at`` / ``resume_source`` / ``resume_via`` - the last re-admission on
  this channel: a colleague clearing the opt-out, or the customer resuming
  through the provider. A replay of older evidence never overrides a newer
  resume (OMNI-030).

Opt-out is the only thing recorded. Opt-*in* is not a column, because a
campaign can only reach someone who has written to this business on that
channel at all - the audience is built from conversations, and there is no
route that uploads a list of numbers (CAMPAIGNS.md).

The key carries the workspace, and the contact is reached through the
workspace-agreed key `contacts (tenant_id, id)`, so a consent can never name
another workspace's contact.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    PrimaryKeyConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.channel import CHANNEL_TYPE, Channel
from app.shared.database.base import Base, TenantScopedMixin, TimestampMixin, UUIDPrimaryKeyMixin
from app.shared.database.enum_types import _enum_type


class OptOutSource(StrEnum):
    """Who decided this person should stop receiving campaigns.

    Recorded because the two are not equivalent. A customer's own "stop" is
    theirs to reverse and a workspace should think hard before overriding it; a
    colleague's is an operational note about someone they spoke to.
    """

    CUSTOMER = "customer"
    TEAM = "team"


class OptOutVia(StrEnum):
    """By which evidence an opt-out reached Wasla (OMNI-030, OMNI-046).

    Beside `OptOutSource`, which says who decided: a customer's tapped button,
    their stop word and the provider's own preference record are all the
    customer's decision, arriving by different routes - and which route is what
    an operator counts, and what tells a replay apart from a live request.
    """

    #: The whole message was a stop word.
    MESSAGE = "message"
    #: A tapped button: its words were a stop phrase, or its payload one the
    #: workspace marked as the marketing opt-out.
    REPLY_ACTION = "reply_action"
    #: The provider's own record of the person's preference (WhatsApp
    #: `user_preferences`, `marketing_messages: stop`).
    PROVIDER_PREFERENCE = "provider_preference"
    #: The provider refused a send because the person stopped marketing
    #: messages (WhatsApp error 131050).
    PROVIDER_REFUSAL = "provider_refusal"
    #: Recovered from retained evidence by the operator command, after the
    #: live path had missed it.
    REPLAY = "replay"
    #: Recorded by a colleague through the API.
    TEAM = "team"
    #: The provider accepted a send and later reported it failed because the
    #: person stopped marketing messages (131050 on a `failed` status, CMP-10).
    #: Last, because 0105 appends the label (`ALTER TYPE ... ADD VALUE`).
    PROVIDER_STATUS = "provider_status"


OPT_OUT_SOURCE_TYPE = _enum_type(OptOutSource, name="opt_out_source")
OPT_OUT_VIA_TYPE = _enum_type(OptOutVia, name="opt_out_via")


class ContactChannelConsent(Base, TenantScopedMixin, TimestampMixin):
    """Whether one contact accepts marketing on one channel."""

    __tablename__ = "contact_channel_consents"
    __table_args__ = (
        PrimaryKeyConstraint(
            "tenant_id", "contact_id", "channel", name="pk_contact_channel_consents"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "contact_id"],
            ["contacts.tenant_id", "contacts.id"],
            name="fk_contact_channel_consents_tenant_contact",
            ondelete="CASCADE",
        ),
        # Restated, not inherited: see TenantScopedMixin.
        Index("ix_contact_channel_consents_tenant_id", "tenant_id"),
        # An opt-out is recorded with who decided it, or not at all.
        CheckConstraint(
            "(marketing_opt_out_at IS NULL) = (opt_out_source IS NULL)",
            name="opt_out_has_source",
        ),
        CheckConstraint(
            "opt_out_via IS NULL OR marketing_opt_out_at IS NOT NULL", name="via_needs_opt_out"
        ),
        CheckConstraint(
            "(resume_source IS NULL AND resume_via IS NULL) OR resumed_at IS NOT NULL",
            name="resume_provenance_needs_resume",
        ),
    )

    contact_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    channel: Mapped[Channel] = mapped_column(CHANNEL_TYPE, nullable=False)
    marketing_opt_out_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    opt_out_source: Mapped[OptOutSource | None] = mapped_column(OPT_OUT_SOURCE_TYPE, nullable=True)
    opt_out_via: Mapped[OptOutVia | None] = mapped_column(OPT_OUT_VIA_TYPE, nullable=True)
    resumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resume_source: Mapped[OptOutSource | None] = mapped_column(OPT_OUT_SOURCE_TYPE, nullable=True)
    resume_via: Mapped[OptOutVia | None] = mapped_column(OPT_OUT_VIA_TYPE, nullable=True)

    @property
    def accepts_marketing(self) -> bool:
        """Whether marketing may reach this person on this channel."""
        return self.marketing_opt_out_at is None


class ConsentAction(StrEnum):
    """What happened to a person's marketing consent on one channel."""

    OPTED_OUT = "opted_out"
    OPT_OUT_CLEARED = "opt_out_cleared"


CONSENT_ACTION_TYPE = _enum_type(ConsentAction, name="consent_action")


class ContactConsentEvent(Base, UUIDPrimaryKeyMixin, TenantScopedMixin):
    """One change of a person's marketing consent on one channel (FEB-19, CD-06).

    `contact_channel_consents` holds the state and overwrites it: a clear
    forgets when the stop was recorded and by which evidence. This is the
    history - append-only, written by `app.modules.contacts.services.opt_out` in the transaction
    that changes the state and by nothing else, and never updated or deleted
    by a route.

    `source` and `via` are the state's own vocabulary (who decided, by which
    evidence). `actor_user_id` is the member who recorded or cleared it, null
    when the customer or the provider did. The time is the server's clock at
    the insert, like a lead's activity (CRM-16), so two events of one
    transaction still order.

    An opt-out older than this table has no row; the API shows it from the
    state's own timestamp, marked as predating the history.
    """

    __tablename__ = "contact_consent_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "contact_id"],
            ["contacts.tenant_id", "contacts.id"],
            name="fk_contact_consent_events_tenant_contact",
            ondelete="CASCADE",
        ),
        # Restated, not inherited: see TenantScopedMixin.
        Index("ix_contact_consent_events_tenant_id", "tenant_id"),
        # One contact's history, newest first, paged by (created_at, id).
        Index(
            "ix_contact_consent_events_contact",
            "tenant_id",
            "contact_id",
            text("created_at DESC"),
            text("id DESC"),
        ),
    )

    contact_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    channel: Mapped[Channel] = mapped_column(CHANNEL_TYPE, nullable=False)
    action: Mapped[ConsentAction] = mapped_column(CONSENT_ACTION_TYPE, nullable=False)
    source: Mapped[OptOutSource] = mapped_column(OPT_OUT_SOURCE_TYPE, nullable=False)
    via: Mapped[OptOutVia] = mapped_column(OPT_OUT_VIA_TYPE, nullable=False)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )


__all__ = [
    "CONSENT_ACTION_TYPE",
    "OPT_OUT_SOURCE_TYPE",
    "OPT_OUT_VIA_TYPE",
    "ConsentAction",
    "ContactChannelConsent",
    "ContactConsentEvent",
    "OptOutSource",
    "OptOutVia",
]
