"""A customer, and every address a provider knows them by."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Final

from sqlalchemy import (
    CheckConstraint,
    Connection,
    DateTime,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    event,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.modules.channels.contracts import (
    IDENTITY_KIND_TYPE,
    IDENTITY_SCOPE_TYPE,
    IDENTITY_SOURCE_TYPE,
    MAX_IDENTITY_VALUE_LENGTH,
    MAX_SCOPE_REF_LENGTH,
    IdentityKind,
    IdentityScope,
    IdentitySource,
)
from app.shared.channel import CHANNEL_TYPE, Channel
from app.shared.database.base import Base, TenantScopedMixin, TimestampMixin, UUIDPrimaryKeyMixin

#: The longest name a member may give a contact: a lead's name bound (CD-02).
MAX_CONTACT_NAME_LENGTH: Final = 200


def shown_name(name: str | None, profile_name: str | None) -> str | None:
    """The name a customer is shown under: the member-given one, else the channel's (CD-05).

    The one rule behind `ContactRead.display_name` and a conversation's
    `participant.display_name`, so the two cannot disagree.
    """
    return name if name else profile_name


class Contact(Base, UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin):
    """A customer: the person the CRM knows, in one workspace.

    Who the customer *is to a provider* is not here any more. That is
    `ContactIdentity` - a WhatsApp phone number, a WhatsApp business-scoped user
    id, and on later channels whatever those providers call a person - and a
    contact may hold several (OMNI-001, ADR-118).

    `wa_id` stays for the compatibility window as the contact's WhatsApp phone
    number, kept equal to its phone identity by a trigger. It is nullable
    because a WhatsApp user with a username can write without Meta telling the
    business their number at all (OMNI-002): that customer is a contact with a
    business-scoped identity and no phone.

    Unique per workspace rather than globally: the same person may be a customer
    of two businesses on the platform, and those must be separate records.
    """

    __tablename__ = "contacts"
    # Restated, not inherited: see TenantScopedMixin.
    __table_args__ = (
        UniqueConstraint("tenant_id", "wa_id", name="uq_contacts_tenant_id_wa_id"),
        # Redundant as a uniqueness claim - `id` is the primary key, so
        # `(tenant_id, id)` cannot repeat - and required as a *target*: a
        # composite foreign key can only reference a uniquely constrained set of
        # columns. `conversations` points here through one (ADR-100).
        UniqueConstraint("tenant_id", "id", name="uq_contacts_tenant_id_id"),
        Index("ix_contacts_tenant_id", "tenant_id"),
        # The contact picker without a number, most recently seen first
        # (PG-07). 0116.
        Index(
            "ix_contacts_tenant_id_last_seen_at",
            "tenant_id",
            text("last_seen_at DESC NULLS LAST"),
            "id",
        ),
    )

    # Deprecated: read a contact's identities instead (docs/API.md).
    wa_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # The name the channel gave: what the customer typed on their profile. The
    # webhook keeps it current, and nothing else writes it.
    display_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # The name a member gave (FEB-19, CD-02). NULL is "no name given". Never
    # written by the webhook, the agent or anything automatic, and shown before
    # the channel's name wherever a customer is named (`shown_name`). 0140.
    name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # When this workspace last sent the person a marketing template - from any
    # campaign, or by hand (FREQ-01). Claimed by one conditional UPDATE in the
    # send intent's transaction; at most one marketing message per 24 hours.
    # Null for somebody never sent one. 0113.
    last_marketing_sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


def install_contact_phone_identity(_target: object, connection: Connection, **_kwargs: Any) -> None:
    """Create the phone-identity trigger beside `contacts` in a model-built schema."""
    connection.exec_driver_sql(CONTACT_PHONE_IDENTITY_FUNCTION)
    connection.exec_driver_sql(CONTACT_PHONE_IDENTITY_TRIGGER)


# The compatibility triggers of ADR-117/118, for a model-built schema. A
# migrated one gets them from 0082.
event.listen(Contact.__table__, "after_create", install_contact_phone_identity)


class ContactIdentity(Base, UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin):
    """One address a provider uses for one of a workspace's contacts.

    Unique on `(tenant, channel, kind, scope, scope_ref, value)`, which is the
    whole of the identity rule: the same value in two workspaces is two people,
    and so is the same value on two channels or in two provider scopes. A value
    is never unique on its own and never unique per workspace alone (OMNI-001).

    A WhatsApp contact holds at most one phone identity, and it is always the
    contact's `wa_id` - a trigger on `contacts` keeps the two equal for every
    writer during the compatibility window (`CONTACT_PHONE_IDENTITY`).
    """

    __tablename__ = "contact_identities"
    __table_args__ = (
        Index("ix_contact_identities_tenant_id_contact_id", "tenant_id", "contact_id"),
        Index("ix_contact_identities_connection_id", "connection_id"),
        UniqueConstraint(
            "tenant_id",
            "channel",
            "kind",
            "scope",
            "scope_ref",
            "value",
            name="uq_contact_identities_scoped_value",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_contact_identities_tenant_id_id"),
        # The target of a campaign recipient's pinned identity: one of that
        # recipient's own contact's identities, in its workspace.
        UniqueConstraint(
            "tenant_id", "contact_id", "id", name="uq_contact_identities_tenant_id_contact_id_id"
        ),
        # The target of the conversation's participant key: the identity a
        # conversation addresses belongs to that conversation's contact, in its
        # workspace, on its channel - three agreements the database checks.
        UniqueConstraint(
            "tenant_id",
            "contact_id",
            "id",
            "channel",
            name="uq_contact_identities_tenant_id_contact_id_id_channel",
        ),
        # At most one WhatsApp phone per contact, so `contacts.wa_id` and the
        # phone identity can never disagree about which number a person has.
        Index(
            "uq_contact_identities_one_whatsapp_phone",
            "tenant_id",
            "contact_id",
            unique=True,
            postgresql_where=text("channel = 'whatsapp' AND kind = 'phone'"),
        ),
        ForeignKeyConstraint(
            ["tenant_id", "contact_id"],
            ["contacts.tenant_id", "contacts.id"],
            name="fk_contact_identities_tenant_contact",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "connection_id"],
            ["channel_connections.tenant_id", "channel_connections.id"],
            name="fk_contact_identities_tenant_connection",
            ondelete="CASCADE",
        ),
        CheckConstraint("value <> ''", name="value_present"),
        # The scope and its reference agree, so a lookup can never be asked a
        # question the row cannot answer: a workspace identity names no scope,
        # a provider-account identity names one, and a connection identity
        # names its connection - as a key, and as the reference.
        CheckConstraint(
            "(scope = 'workspace' AND scope_ref = '' AND connection_id IS NULL)"
            " OR (scope = 'provider_account' AND scope_ref <> '' AND connection_id IS NULL)"
            " OR (scope = 'connection' AND connection_id IS NOT NULL"
            " AND scope_ref = connection_id::text)",
            name="scope_shape",
        ),
    )

    contact_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    channel: Mapped[Channel] = mapped_column(CHANNEL_TYPE, nullable=False)
    kind: Mapped[IdentityKind] = mapped_column(IDENTITY_KIND_TYPE, nullable=False)
    scope: Mapped[IdentityScope] = mapped_column(IDENTITY_SCOPE_TYPE, nullable=False)
    scope_ref: Mapped[str] = mapped_column(String(MAX_SCOPE_REF_LENGTH), nullable=False)
    connection_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    value: Mapped[str] = mapped_column(String(MAX_IDENTITY_VALUE_LENGTH), nullable=False)
    source: Mapped[IdentitySource] = mapped_column(IDENTITY_SOURCE_TYPE, nullable=False)


#: Keeps a contact's WhatsApp phone identity equal to its `wa_id`, for every
#: writer. A phone already belonging to a different contact is refused rather
#: than skipped: two contacts claiming one number is the merge this model
#: exists to make impossible, and silence would hide it.
CONTACT_PHONE_IDENTITY_FUNCTION: Final = """
CREATE OR REPLACE FUNCTION wasla_contact_phone_identity() RETURNS trigger
LANGUAGE plpgsql
SET search_path = public, pg_catalog
AS $$
DECLARE
    owner uuid;
BEGIN
    IF NEW.wa_id IS NULL THEN
        RETURN NEW;
    END IF;
    INSERT INTO contact_identities (
        id, tenant_id, contact_id, channel, kind, scope, scope_ref, connection_id, value, source
    ) VALUES (
        gen_random_uuid(), NEW.tenant_id, NEW.id, 'whatsapp', 'phone', 'workspace', '', NULL,
        NEW.wa_id, 'provider'
    )
    ON CONFLICT ON CONSTRAINT uq_contact_identities_scoped_value DO NOTHING;
    SELECT contact_id INTO owner
      FROM contact_identities
     WHERE tenant_id = NEW.tenant_id AND channel = 'whatsapp' AND kind = 'phone'
       AND scope = 'workspace' AND scope_ref = '' AND value = NEW.wa_id;
    IF owner IS DISTINCT FROM NEW.id THEN
        RAISE EXCEPTION 'uq_contact_identities_scoped_value: phone of % held by %', NEW.id, owner
            USING ERRCODE = 'unique_violation', CONSTRAINT = 'uq_contact_identities_scoped_value';
    END IF;
    RETURN NEW;
END;
$$
"""

CONTACT_PHONE_IDENTITY_TRIGGER: Final = """
CREATE TRIGGER trg_contacts_phone_identity
AFTER INSERT OR UPDATE OF wa_id ON contacts
FOR EACH ROW EXECUTE FUNCTION wasla_contact_phone_identity()
"""


__all__ = ["ContactIdentity"]
