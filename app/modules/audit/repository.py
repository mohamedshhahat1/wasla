"""Reading the audit trail.

Two readers, and the split is the one this codebase makes everywhere a query
legitimately crosses workspaces. A workspace reads its own entries through the
scoped repository; platform staff read every entry — including the ones with no
workspace at all — through a separate class that is obviously not scoped.

There is no write method here. Entries are staged by `AuditTrail`, and giving
this class an `update` or a `delete` would be handing somebody the ability to
edit the record of what they did.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import ColumnElement, Select, and_, literal, or_, select, tuple_

from app.modules.audit import ports
from app.modules.audit.models import AuditAction, AuditLog
from app.shared.database.repository import BaseRepository, TenantScopedRepository


def _filtered(
    statement: Select[tuple[AuditLog]],
    *,
    actions: Sequence[AuditAction] | None,
    actor_id: uuid.UUID | None,
    since: datetime | None,
    until: datetime | None,
) -> Select[tuple[AuditLog]]:
    """The same predicate for both readers, so they cannot disagree."""
    if actions:
        statement = statement.where(AuditLog.action.in_(list(actions)))
    if actor_id is not None:
        statement = statement.where(AuditLog.actor_id == actor_id)
    if since is not None:
        statement = statement.where(AuditLog.occurred_at >= since)
    if until is not None:
        statement = statement.where(AuditLog.occurred_at < until)
    return statement


class AuditLogRepository(TenantScopedRepository[AuditLog]):
    """One workspace's trail."""

    model = AuditLog

    def _tenant_filter(self) -> ColumnElement[bool]:
        return AuditLog.tenant_id == self.tenant_id

    async def list_entries(
        self,
        *,
        actions: Sequence[AuditAction] | None = None,
        actor_id: uuid.UUID | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        limit: int = 50,
    ) -> list[AuditLog]:
        """Newest first, which is the only order anybody reads a log in."""
        statement = _filtered(
            self._select(),
            actions=actions,
            actor_id=actor_id,
            since=since,
            until=until,
        )
        return await self._all(
            statement.order_by(AuditLog.occurred_at.desc(), AuditLog.id.desc()).limit(limit)
        )

    async def latest_about(self, target_types: Sequence[str], *, limit: int) -> list[AuditLog]:
        """The newest entries about things of these kinds."""
        return await self._all(
            self._select()
            .where(AuditLog.target_type.in_(target_types))
            .order_by(AuditLog.occurred_at.desc(), AuditLog.id.desc())
            .limit(limit)
        )

    async def campaign_activity(
        self,
        campaign_id: uuid.UUID,
        *,
        limit: int,
        before: tuple[datetime, uuid.UUID] | None = None,
    ) -> list[tuple[AuditLog, str | None]]:
        """One campaign's entries, newest first, with each person's name (PG-05).

        Everything recorded against the campaign, and the copies made of it
        (`campaign_duplicated` names its source). Keyset-paged by
        `(occurred_at, id)`; `before` is the last entry of the previous page.
        """
        statement = select(AuditLog, ports.full_name_of()(AuditLog.actor_id)).where(
            self._tenant_filter(),
            or_(
                and_(AuditLog.target_type == "campaign", AuditLog.target_id == campaign_id),
                and_(
                    AuditLog.action == AuditAction.CAMPAIGN_DUPLICATED,
                    AuditLog.meta["source_id"].astext == str(campaign_id),
                ),
            ),
        )
        if before is not None:
            statement = statement.where(
                tuple_(AuditLog.occurred_at, AuditLog.id)
                < tuple_(
                    literal(before[0], AuditLog.occurred_at.type),
                    literal(before[1], AuditLog.id.type),
                )
            )
        rows = await self.session.execute(
            statement.order_by(AuditLog.occurred_at.desc(), AuditLog.id.desc()).limit(limit)
        )
        return [(entry, name) for entry, name in rows.all()]


class PlatformAuditLogRepository(BaseRepository[AuditLog]):
    """Every entry, across every workspace and the platform itself.

    Deliberately unscoped and deliberately its own class. Nothing constructs it
    except the platform layer, whose routes are behind the platform-role
    dependency — and the entries it exists to show are precisely the ones those
    same people generate.
    """

    model = AuditLog

    async def list_entries(
        self,
        *,
        tenant_id: uuid.UUID | None = None,
        actions: Sequence[AuditAction] | None = None,
        actor_id: uuid.UUID | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        limit: int = 50,
        target_type: str | None = None,
        target_id: uuid.UUID | None = None,
        before: tuple[datetime, uuid.UUID] | None = None,
    ) -> list[AuditLog]:
        """Newest first by `(occurred_at, id)`, optionally narrowed.

        `tenant_id` narrows; it does not scope. Omitting it returns platform
        actions alongside workspace ones, which is the view an investigation
        actually needs. `target_type` / `target_id` narrow to one object's
        history (PLAT-G6). `before` is a keyset cursor: entries strictly after
        `(occurred_at, id)` in this order - the whole pair, so entries that
        share a timestamp are neither skipped nor repeated across pages.
        """
        statement = _filtered(
            self._select(),
            actions=actions,
            actor_id=actor_id,
            since=since,
            until=until,
        )
        if tenant_id is not None:
            statement = statement.where(AuditLog.tenant_id == tenant_id)
        if target_type is not None:
            statement = statement.where(AuditLog.target_type == target_type)
        if target_id is not None:
            statement = statement.where(AuditLog.target_id == target_id)
        if before is not None:
            statement = statement.where(
                tuple_(AuditLog.occurred_at, AuditLog.id)
                < tuple_(
                    literal(before[0], AuditLog.occurred_at.type),
                    literal(before[1], AuditLog.id.type),
                )
            )
        return await self._all(
            statement.order_by(AuditLog.occurred_at.desc(), AuditLog.id.desc()).limit(limit)
        )
