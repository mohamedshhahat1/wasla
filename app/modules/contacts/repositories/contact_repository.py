"""The customers of one workspace."""

from __future__ import annotations

import uuid

from sqlalchemy import ColumnElement

from app.modules.contacts.models.contact import Contact
from app.shared.database.repository import TenantScopedRepository

# The two identity constraints inbound projection races on. Named so each
# conflict handler recognises its own: any other integrity failure on those
# inserts is a bug rather than a burst of traffic.
CONTACT_IDENTITY_CONSTRAINT = "uq_contacts_tenant_id_wa_id"


class ContactRepository(TenantScopedRepository[Contact]):
    """Customers of one workspace."""

    model = Contact

    def _tenant_filter(self) -> ColumnElement[bool]:
        return Contact.tenant_id == self.tenant_id

    async def get_by_id(self, contact_id: uuid.UUID) -> Contact | None:
        return await self._first(self._select().where(Contact.id == contact_id))

    async def require_by_id(self, contact_id: uuid.UUID) -> Contact:
        return await self._require(self._select().where(Contact.id == contact_id))
