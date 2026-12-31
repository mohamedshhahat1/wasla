"""Who a conversation is with."""

from __future__ import annotations

import uuid
from collections.abc import Collection
from dataclasses import dataclass

from sqlalchemy import ColumnElement, and_, select

from app.modules.contacts.models.contact import Contact, ContactIdentity, shown_name
from app.modules.conversations import ports
from app.shared.database.repository import TenantScopedRepository


@dataclass(frozen=True, slots=True)
class Participant:
    """Who a conversation is with: the identity it addresses, the name, the active lead."""

    identity: ContactIdentity
    display_name: str | None
    lead_id: uuid.UUID | None


class ParticipantRepository(TenantScopedRepository[ContactIdentity]):
    """Who one workspace's conversations are with, read for the inbox."""

    model = ContactIdentity

    def _tenant_filter(self) -> ColumnElement[bool]:
        return ContactIdentity.tenant_id == self.tenant_id

    async def by_identity(
        self, identity_ids: Collection[uuid.UUID]
    ) -> dict[uuid.UUID, Participant]:
        """Who each of these identities is, by identity id, in one query (FEB-04).

        The identity, its contact's name - the one a member gave, else the
        channel's (`shown_name`) - and the
        contact's open lead, if it has one. Every table is held to this
        workspace by its own tenant column.
        """
        if not identity_ids:
            return {}
        query = (
            select(
                ContactIdentity,
                Contact.display_name,
                Contact.name,
                ports.open_lead()(ContactIdentity.tenant_id, ContactIdentity.contact_id),
            )
            .join(
                Contact,
                and_(
                    Contact.tenant_id == ContactIdentity.tenant_id,
                    Contact.id == ContactIdentity.contact_id,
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
