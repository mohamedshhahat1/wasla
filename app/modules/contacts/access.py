"""What other modules may read and record of this one's tables, a function for each need.

The repositories stay private: what is not here, nobody else can do.
"""

from __future__ import annotations

import uuid

from sqlalchemy import ColumnElement, SQLColumnExpression
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.channels.contracts import IdentityKind, IdentityScope
from app.modules.contacts.models.consent import ContactChannelConsent
from app.modules.contacts.models.contact import Contact, ContactIdentity
from app.modules.contacts.repositories.consent_repository import ContactConsentRepository, refused
from app.modules.contacts.repositories.contact_repository import ContactRepository
from app.modules.contacts.repositories.identity_repository import ContactIdentityRepository
from app.shared.channel import Channel


async def accepts_marketing(
    session: AsyncSession, contact_id: uuid.UUID, channel: Channel, *, tenant_id: uuid.UUID
) -> bool:
    """Whether marketing may reach this person on `channel`: no opt-out recorded there."""
    return await ContactConsentRepository(session, tenant_id=tenant_id).accepts_marketing(
        contact_id, channel
    )


async def find_consent(
    session: AsyncSession, contact_id: uuid.UUID, channel: Channel, *, tenant_id: uuid.UUID
) -> ContactChannelConsent | None:
    """What this contact has said about marketing on this channel, if anything."""
    return await ContactConsentRepository(session, tenant_id=tenant_id).get(contact_id, channel)


async def require_identity(
    session: AsyncSession, identity_id: uuid.UUID, *, tenant_id: uuid.UUID
) -> ContactIdentity:
    """This workspace's identity, or a tenant-scoped miss."""
    return await ContactIdentityRepository(session, tenant_id=tenant_id).require_by_id(identity_id)


async def find_identity(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    channel: Channel,
    kind: IdentityKind,
    scope: IdentityScope,
    scope_ref: str,
    value: str,
) -> ContactIdentity | None:
    """The identity with exactly this scoped value, in this workspace, if one exists."""
    return await ContactIdentityRepository(session, tenant_id=tenant_id).find(
        channel=channel, kind=kind, scope=scope, scope_ref=scope_ref, value=value
    )


async def require_contact(
    session: AsyncSession, contact_id: uuid.UUID, *, tenant_id: uuid.UUID
) -> Contact:
    """This workspace's contact, or a tenant-scoped miss."""
    return await ContactRepository(session, tenant_id=tenant_id).require_by_id(contact_id)


async def find_contact(
    session: AsyncSession, contact_id: uuid.UUID, *, tenant_id: uuid.UUID
) -> Contact | None:
    """One of this workspace's contacts, if it is one."""
    return await ContactRepository(session, tenant_id=tenant_id).get_by_id(contact_id)


def marketing_refused(
    tenant_id: uuid.UUID,
    contact_id: SQLColumnExpression[uuid.UUID],
    channel: SQLColumnExpression[Channel] | Channel,
) -> ColumnElement[bool]:
    """SQL: this contact has opted out of marketing on this channel (ENT-19)."""
    return refused(tenant_id, contact_id, channel)


def name_if_unnamed(contact: Contact, name: str) -> None:
    """Give a contact its first name. A member's own and the profile's both win (CT-05)."""
    if contact.name is None and contact.display_name is None:
        contact.display_name = name


__all__ = [
    "accepts_marketing",
    "find_consent",
    "find_contact",
    "find_identity",
    "marketing_refused",
    "name_if_unnamed",
    "require_contact",
    "require_identity",
]
