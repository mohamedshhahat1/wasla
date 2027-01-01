"""Contact API contracts (FEB-19).

A contact's read, the one edit a person may make - the name the team gives the
customer - and the history of its marketing consent. Identities are read only:
they are what the channel reported, never typed (CRM-20, ADR-122).
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.modules.billing.entitlements.entitlement_terms import ordered
from app.modules.channels.contracts import IdentityKind
from app.modules.contacts.models.consent import (
    ConsentAction,
    ContactChannelConsent,
    OptOutSource,
    OptOutVia,
)
from app.modules.contacts.models.contact import (
    MAX_CONTACT_NAME_LENGTH,
    Contact,
    ContactIdentity,
    shown_name,
)
from app.modules.contacts.services.contact_service import ConsentEventView, ContactView
from app.shared.channel import Channel
from app.shared.http.payload import _Payload
from app.shared.text.text import StorableText

#: The `error_code` of a name that is empty once trimmed (send null to clear it).
CONTACT_NAME_INVALID = "contact_name_invalid"

#: The picker's largest page and longest search (PG-07).
MAX_PICKER_PAGE = 50
MAX_PICKER_SEARCH = 100


class ContactIdentityRead(BaseModel):
    """One way a channel addresses this person: a phone number, a business-scoped id."""

    id: uuid.UUID
    channel: Channel
    kind: IdentityKind
    value: str

    @classmethod
    def from_model(cls, identity: ContactIdentity) -> Self:
        return cls(
            id=identity.id, channel=identity.channel, kind=identity.kind, value=identity.value
        )


class ChannelConsentRead(BaseModel):
    """A person's marketing consent on one channel, and the identities it covers (ENT-19).

    A STOP on WhatsApp covers every WhatsApp number of the workspace and each
    way WhatsApp addresses the person - phone and business-scoped id alike -
    and nothing on another channel.
    """

    channel: Channel
    opted_out: bool
    marketing_opt_out_at: datetime | None
    opt_out_source: OptOutSource | None
    opt_out_via: OptOutVia | None
    resumed_at: datetime | None
    identities: list[ContactIdentityRead]


class ContactRead(BaseModel):
    """A customer as a member reads them.

    `profile_name` is the name the channel gave - customer text, never markup -
    and `name` the one a member gave, or null. `display_name` is the name to
    show: `name`, else `profile_name`, else null; a conversation's
    `participant.display_name` follows the same rule.

    Consent is per channel (ENT-19): `channels` reads exactly as the opt-out
    answer does. `opted_out` is true when any channel is opted out and
    `opted_out_at` is the earliest standing refusal - a summary for a badge,
    never a person-wide switch.

    `created_at` is when this business first heard from them; `last_inbound_at`
    their newest message on any conversation, or null.
    """

    id: uuid.UUID
    identities: list[ContactIdentityRead]
    profile_name: str | None
    name: str | None
    display_name: str | None
    channels: list[ChannelConsentRead]
    opted_out: bool
    opted_out_at: datetime | None
    created_at: datetime
    last_inbound_at: datetime | None

    @classmethod
    def from_view(cls, view: ContactView) -> Self:
        contact = view.contact
        standing = [
            consent.marketing_opt_out_at
            for consent in view.consents
            if consent.marketing_opt_out_at is not None
        ]
        return cls(
            id=contact.id,
            identities=[ContactIdentityRead.from_model(identity) for identity in view.identities],
            profile_name=contact.display_name,
            name=contact.name,
            display_name=shown_name(contact.name, contact.display_name),
            channels=consent_channels(view.identities, view.consents),
            opted_out=bool(standing),
            opted_out_at=min(standing) if standing else None,
            created_at=contact.created_at,
            last_inbound_at=view.last_inbound_at,
        )


class ContactUpdateRequest(BaseModel):
    """The one edit: the name the team gives the customer.

    `name` is required: a string sets it, null takes it away. It is trimmed;
    one that is empty afterwards is refused (422 `contact_name_invalid`) - send
    null to clear. Any other key is refused: an identity is never edited.
    """

    model_config = ConfigDict(extra="forbid")

    name: StorableText | None = Field(max_length=MAX_CONTACT_NAME_LENGTH)

    @field_validator("name")
    @classmethod
    def _trimmed(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None


class ConsentEventActor(BaseModel):
    """The member who recorded or cleared an opt-out; kept by name after they leave."""

    user_id: uuid.UUID
    display_name: str | None


class ConsentEventRead(BaseModel):
    """One change of a contact's marketing consent on one channel (CD-06).

    `source` is who decided (`customer`, `team`) and `via` by which evidence.
    `by` is the member who recorded it, null when the customer or the provider
    did. A row with `before_history: true` is an opt-out recorded before the
    history was kept: it has no `id`, `source`, `via` or `by`, and `at` is the
    refusal's own time.
    """

    id: uuid.UUID | None
    channel: Channel
    action: ConsentAction
    source: OptOutSource | None
    via: OptOutVia | None
    by: ConsentEventActor | None
    at: datetime
    before_history: bool

    @classmethod
    def from_view(cls, view: ConsentEventView) -> Self:
        return cls(
            id=view.id,
            channel=view.channel,
            action=view.action,
            source=view.source,
            via=view.via,
            by=(
                ConsentEventActor(user_id=view.actor_user_id, display_name=view.actor_name)
                if view.actor_user_id is not None
                else None
            ),
            at=view.at,
            before_history=view.before_history,
        )


class OptOutRequest(_Payload):
    """Who decided, and on which channel (ENT-19): an opt-out is never person-wide."""

    channel: Channel
    source: OptOutSource = OptOutSource.TEAM


def consent_channels(
    identities: Sequence[ContactIdentity], consents: Sequence[ContactChannelConsent]
) -> list[ChannelConsentRead]:
    """A person's consent channel by channel, with the identities each covers (ENT-19).

    One entry for every channel the person has an identity or a recorded
    consent on, in vocabulary order. Shared by the opt-out answer and the
    contact read (FEB-19), so the two describe consent the same way.
    """
    by_channel = {consent.channel: consent for consent in consents}
    present = {identity.channel for identity in identities} | set(by_channel)
    channels = []
    for channel in ordered(present):
        consent = by_channel.get(channel)
        channels.append(
            ChannelConsentRead(
                channel=channel,
                opted_out=consent is not None and not consent.accepts_marketing,
                marketing_opt_out_at=consent.marketing_opt_out_at if consent else None,
                opt_out_source=consent.opt_out_source if consent else None,
                opt_out_via=consent.opt_out_via if consent else None,
                resumed_at=consent.resumed_at if consent else None,
                identities=[
                    ContactIdentityRead.from_model(identity)
                    for identity in identities
                    if identity.channel is channel
                ],
            )
        )
    return channels


class ContactOptOutRead(BaseModel):
    """A person's marketing consent, channel by channel (ENT-19).

    `channels` has one entry for every channel the person has an identity or a
    recorded consent on, in vocabulary order; a channel with no entry has
    never been written on and never opted out. `identities` lists every
    identity, whatever its channel. `wa_id` is the WhatsApp phone number when
    there is one, and null for a customer WhatsApp knows only by username
    (OMNI-002).
    """

    id: uuid.UUID
    wa_id: str | None = Field(
        deprecated=(
            "Read the whatsapp `phone` entry of identities instead; null for a "
            "customer known only by a business-scoped id. Kept until clients have "
            "moved (docs/API.md)."
        ),
    )
    display_name: str | None
    channels: list[ChannelConsentRead]
    identities: list[ContactIdentityRead]

    @classmethod
    def from_model(
        cls,
        contact: Contact,
        *,
        identities: Sequence[ContactIdentity],
        consents: Sequence[ContactChannelConsent],
    ) -> Self:
        channels = consent_channels(identities, consents)
        return cls(
            id=contact.id,
            wa_id=contact.wa_id,
            display_name=contact.display_name,
            channels=channels,
            identities=[ContactIdentityRead.from_model(identity) for identity in identities],
        )


__all__ = [
    "CONTACT_NAME_INVALID",
    "ChannelConsentRead",
    "ConsentEventActor",
    "ConsentEventRead",
    "ContactIdentityRead",
    "ContactOptOutRead",
    "ContactRead",
    "ContactUpdateRequest",
    "OptOutRequest",
    "consent_channels",
]
