"""The addresses providers use for a workspace's customers."""

from __future__ import annotations

import uuid
from collections.abc import Collection

from sqlalchemy import ColumnElement, and_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.modules.channels.contracts import IdentityKind, IdentityScope, IdentitySource
from app.modules.contacts.models.contact import Contact, ContactIdentity, shown_name
from app.modules.conversations.repositories.participants import Participant
from app.modules.leads.models import Lead, LeadStatus
from app.shared.channel import Channel
from app.shared.database.repository import TenantScopedRepository

# The unique rule an identity insert races on. Named so a conflict on it is read
# as a race and any other integrity failure as the bug it is.
IDENTITY_CONSTRAINT = "uq_contact_identities_scoped_value"


class ContactIdentityRepository(TenantScopedRepository[ContactIdentity]):
    """How providers address one workspace's contacts."""

    model = ContactIdentity

    def _tenant_filter(self) -> ColumnElement[bool]:
        return ContactIdentity.tenant_id == self.tenant_id

    async def get_by_id(self, identity_id: uuid.UUID) -> ContactIdentity | None:
        return await self._first(self._select().where(ContactIdentity.id == identity_id))

    async def require_by_id(self, identity_id: uuid.UUID) -> ContactIdentity:
        return await self._require(self._select().where(ContactIdentity.id == identity_id))

    async def find(
        self,
        *,
        channel: Channel,
        kind: IdentityKind,
        scope: IdentityScope,
        scope_ref: str,
        value: str,
    ) -> ContactIdentity | None:
        """The identity with exactly this scoped value, in this workspace, if one exists."""
        return await self._first(
            self._select().where(
                ContactIdentity.channel == channel,
                ContactIdentity.kind == kind,
                ContactIdentity.scope == scope,
                ContactIdentity.scope_ref == scope_ref,
                ContactIdentity.value == value,
            )
        )

    async def map_by_ids(
        self, identity_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, ContactIdentity]:
        """These identities of this workspace, by id, in one query."""
        if not identity_ids:
            return {}
        rows = await self._all(self._select().where(ContactIdentity.id.in_(identity_ids)))
        return {row.id: row for row in rows}

    async def participants(
        self, identity_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, Participant]:
        """Who each of these identities is, by identity id, in one query (FEB-04).

        The identity, its contact's name - the one a member gave, else the
        channel's (`shown_name`) - and the
        contact's active lead - `uq_leads_active_contact` allows at most one,
        so the outer join never repeats a row. Every join is held to this
        workspace: the contact and the lead by their own tenant column.
        """
        if not identity_ids:
            return {}
        query = (
            select(ContactIdentity, Contact.display_name, Contact.name, Lead.id)
            .join(
                Contact,
                and_(
                    Contact.tenant_id == ContactIdentity.tenant_id,
                    Contact.id == ContactIdentity.contact_id,
                ),
            )
            .outerjoin(
                Lead,
                and_(
                    Lead.tenant_id == ContactIdentity.tenant_id,
                    Lead.contact_id == ContactIdentity.contact_id,
                    Lead.status.not_in([LeadStatus.WON, LeadStatus.LOST]),
                ),
            )
            .where(self._tenant_filter(), ContactIdentity.id.in_(identity_ids))
        )
        rows = await self.session.execute(query)
        return {
            identity.id: Participant(
                identity=identity,
                # The member-given name before the channel's (CD-05).
                display_name=shown_name(name, profile_name),
                lead_id=lead_id,
            )
            for identity, profile_name, name, lead_id in rows.all()
        }

    async def map_for_contacts(
        self, contact_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, list[ContactIdentity]]:
        """Every identity of these contacts, by contact, oldest first, in one query."""
        if not contact_ids:
            return {}
        rows = await self._all(
            self._select()
            .where(ContactIdentity.contact_id.in_(contact_ids))
            .order_by(ContactIdentity.created_at, ContactIdentity.id)
        )
        grouped: dict[uuid.UUID, list[ContactIdentity]] = {}
        for row in rows:
            grouped.setdefault(row.contact_id, []).append(row)
        return grouped

    async def list_for_contact(self, contact_id: uuid.UUID) -> list[ContactIdentity]:
        return await self._all(
            self._select()
            .where(ContactIdentity.contact_id == contact_id)
            .order_by(ContactIdentity.created_at, ContactIdentity.id)
        )

    async def phone_of(self, contact_id: uuid.UUID) -> ContactIdentity | None:
        """The contact's WhatsApp phone identity: at most one, by a unique index."""
        return await self._first(
            self._select().where(
                ContactIdentity.contact_id == contact_id,
                ContactIdentity.channel == Channel.WHATSAPP,
                ContactIdentity.kind == IdentityKind.PHONE,
            )
        )

    async def insert(
        self,
        *,
        contact_id: uuid.UUID,
        channel: Channel,
        kind: IdentityKind,
        scope: IdentityScope,
        scope_ref: str,
        connection_id: uuid.UUID | None,
        value: str,
        source: IdentitySource,
    ) -> tuple[ContactIdentity | None, bool]:
        """Attach an identity to a contact, or report who already holds it.

        Returns the identity now holding this scoped value and whether this
        call created it. `ON CONFLICT DO NOTHING` on the scoped-value rule makes
        two deliveries racing to record one person's first message converge on
        one row rather than one of them failing: the loser reads the winner
        back, and the caller decides what that means (ADR-118).
        """
        statement = (
            pg_insert(ContactIdentity)
            .values(
                id=uuid.uuid4(),
                tenant_id=self.tenant_id,
                contact_id=contact_id,
                channel=channel,
                kind=kind,
                scope=scope,
                scope_ref=scope_ref,
                connection_id=connection_id,
                value=value,
                source=source,
            )
            .on_conflict_do_nothing(constraint=IDENTITY_CONSTRAINT)
            .returning(ContactIdentity.id)
        )
        inserted = (await self.session.execute(statement)).scalar_one_or_none()
        found = await self._first(
            self._select()
            .where(
                ContactIdentity.channel == channel,
                ContactIdentity.kind == kind,
                ContactIdentity.scope == scope,
                ContactIdentity.scope_ref == scope_ref,
                ContactIdentity.value == value,
            )
            .execution_options(populate_existing=True)
        )
        return found, inserted is not None


__all__ = ["ContactIdentityRepository"]
