"""The capacity-reduction queue across workspaces (PLAT-G2, ADR-132).

Reads only. Staff see every workspace that is - or was - coming down to a
smaller channel capacity, when each grace ends and what the automatic
fallback would do, so support can reach a customer before it does. Nothing
here resolves, extends, shortens or cancels a reduction: whether staff may is
a product decision this stage leaves open.

Each figure that describes a workspace *now* - its active connections, the
fallback preview, the owner's pre-selection - is read through the same
`ChannelCapacityReductions` the owner's capacity page uses.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.channels.api.capacity_view import capacity_reductions
from app.modules.channels.models.channel_capacity import (
    CapacityReductionCause,
    CapacityReductionStatus,
    ChannelCapacityReduction,
)
from app.modules.channels.repositories.channel_capacity_repository import (
    PlatformCapacityReductionRepository,
    active_connection_counts,
)
from app.modules.channels.schemas.admin_capacity import (
    PlatformCapacityReductionDetail,
    PlatformCapacityReductionRead,
)
from app.modules.channels.schemas.channel_capacity import FallbackPreviewRead
from app.modules.workspaces.public import find_workspace, workspace_names
from app.shared.config.settings import Settings
from app.shared.exceptions import NotFoundError


@dataclass(frozen=True, slots=True)
class Page[T]:
    items: list[T]
    total: int


class CapacityReductionQueue:
    """Every workspace's capacity reductions, for platform staff."""

    def __init__(self, session: AsyncSession, *, settings: Settings) -> None:
        self._session = session
        self._settings = settings
        self._reductions = PlatformCapacityReductionRepository(session)

    async def list_reductions(
        self,
        *,
        statuses: Sequence[CapacityReductionStatus] | None,
        causes: Sequence[CapacityReductionCause] | None,
        tenant_id: uuid.UUID | None,
        grace_ends_before: datetime | None,
        grace_ends_after: datetime | None,
        limit: int,
        offset: int,
    ) -> Page[PlatformCapacityReductionRead]:
        """Across workspaces, the grace ending soonest first, then by id."""
        rows, total = await self._reductions.queue(
            statuses=statuses,
            causes=causes,
            tenant_id=tenant_id,
            grace_ends_before=grace_ends_before,
            grace_ends_after=grace_ends_after,
            limit=limit,
            offset=offset,
        )
        return await self._page(rows, total)

    async def history(
        self, tenant_id: uuid.UUID, *, limit: int, offset: int
    ) -> Page[PlatformCapacityReductionRead]:
        """One workspace's reductions, newest first. 404 for no such workspace."""
        if await find_workspace(self._session, tenant_id) is None:
            raise NotFoundError("No such workspace.")
        rows, total = await self._reductions.history(tenant_id, limit=limit, offset=offset)
        return await self._page(rows, total)

    async def get(self, reduction_id: uuid.UUID) -> PlatformCapacityReductionDetail:
        """One reduction, with the workspace's fallback preview while it is open."""
        reduction = await self._reductions.get_by_id(reduction_id)
        if reduction is None:
            raise NotFoundError("No such capacity reduction.")
        names = await workspace_names(self._session, [reduction.tenant_id])
        active = await active_connection_counts(self._session, [reduction.tenant_id])
        row = await self._read(reduction, names, active=active)
        preview: FallbackPreviewRead | None = None
        preselected: list[uuid.UUID] = []
        if reduction.is_open:
            lifecycle = capacity_reductions(
                self._session, reduction.tenant_id, self._settings, datetime.now(UTC)
            )
            choice = await lifecycle.fallback_preview()
            if choice is not None:
                preview = FallbackPreviewRead(
                    keep=[connection.id for connection in choice.keep],
                    disable=[connection.id for connection in choice.disable],
                )
            preselected = await lifecycle.preselected()
        return PlatformCapacityReductionDetail(
            **row.model_dump(),
            kept_connection_ids=list(reduction.kept_connection_ids or []),
            disabled_connection_ids=list(reduction.disabled_connection_ids or []),
            preselected=preselected,
            automatic_fallback=preview,
        )

    # ------------------------------------------------------------- helpers

    async def _page(
        self, rows: list[ChannelCapacityReduction], total: int
    ) -> Page[PlatformCapacityReductionRead]:
        workspaces = {reduction.tenant_id for reduction in rows}
        active = await active_connection_counts(self._session, workspaces)
        names = await workspace_names(self._session, workspaces)
        return Page(
            items=[await self._read(reduction, names, active=active) for reduction in rows],
            total=total,
        )

    async def _read(
        self,
        reduction: ChannelCapacityReduction,
        names: dict[uuid.UUID, str],
        *,
        active: dict[uuid.UUID, int],
    ) -> PlatformCapacityReductionRead:
        if reduction.is_open:
            choice = await capacity_reductions(
                self._session, reduction.tenant_id, self._settings, datetime.now(UTC)
            ).fallback_preview()
            would_disable = len(choice.disable) if choice is not None else 0
        else:
            would_disable = len(reduction.disabled_connection_ids or [])
        return PlatformCapacityReductionRead(
            id=reduction.id,
            tenant_id=reduction.tenant_id,
            tenant_name=names[reduction.tenant_id],
            cause=reduction.cause,
            status=reduction.status,
            effective_at=reduction.effective_at,
            grace_ends_at=reduction.grace_ends_at,
            target_general_limit=reduction.target_general,
            target_typed_slots=dict(reduction.target_typed),
            target_allowed_channel_types=list(reduction.target_allowed_types),
            active_now=active.get(reduction.tenant_id, 0),
            would_be_disabled_count=would_disable,
            notified_at=reduction.notified_at,
            warned_at=reduction.warned_at,
            resolved_at=reduction.resolved_at,
            topup_purchase_id=reduction.topup_purchase_id,
            revision=reduction.revision,
        )


__all__ = ["CapacityReductionQueue", "Page"]
