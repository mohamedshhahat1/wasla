"""Queueing a notice for everybody who owns a workspace.

The outbox addresses one recipient; who the owners are is the workspace's to say.
Same session, so a notice commits or rolls back with what it is about (ADR-042).
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.identity.models.user import User
from app.modules.notifications.services.email_outbox import EmailOutbox
from app.modules.notifications.services.email_templates import EmailTemplate
from app.modules.workspaces.models.enums import MembershipStatus, TenantRole
from app.modules.workspaces.models.membership import Membership
from app.shared.config.settings import Settings


class OwnerNotices:
    """Enqueue transactional email to a workspace's owners, on the caller's session."""

    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self._session = session
        self._outbox = EmailOutbox(session, settings)

    async def enqueue(
        self,
        *,
        tenant_id: uuid.UUID,
        template: EmailTemplate,
        idempotency_prefix: str,
        context: Mapping[str, object] | None = None,
    ) -> int:
        """Queue one email per active owner of a workspace.

        Owners rather than every member, because billing and lifecycle notices
        are for the people who can act on them. The idempotency key is the
        caller's prefix plus the owner's id, so the same event notifies each
        owner exactly once however often it is replayed - and an owner added
        after the event does not receive history.
        """
        statement = (
            select(User)
            .join(Membership, Membership.user_id == User.id)
            .where(
                Membership.tenant_id == tenant_id,
                Membership.role == TenantRole.TENANT_OWNER,
                Membership.status == MembershipStatus.ACTIVE,
                User.is_active.is_(True),
            )
        )
        owners = list((await self._session.execute(statement)).scalars())
        queued = 0
        for owner in owners:
            row = await self._outbox.enqueue(
                template=template,
                recipient=owner.email,
                idempotency_key=f"{idempotency_prefix}:{owner.id}",
                context=context,
                tenant_id=tenant_id,
                user_id=owner.id,
            )
            if row is not None:
                queued += 1
        return queued
