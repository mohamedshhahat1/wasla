"""The time-driven half of a capacity reduction, asked for by the billing worker (ENT-14)."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.billing.ports import ReductionNotice
from app.modules.channels.models.channel_capacity import ChannelCapacityReduction
from app.modules.channels.repositories.channel_capacity_repository import (
    PlatformCapacityReductionRepository,
    active_connections,
)


async def due_reductions(
    session: AsyncSession, *, now: datetime, limit: int
) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """(reduction, workspace) for one batch whose grace has ended, oldest first."""
    return await PlatformCapacityReductionRepository(session).due(now=now, limit=limit)


async def claim_reduction_notices(
    session: AsyncSession, *, now: datetime, warn_ahead: timedelta, limit: int
) -> list[ReductionNotice]:
    """The graces that began and those nearly over, each marked as told.

    The caller queues the e-mail in this same transaction, so a notice is
    marked and queued together or not at all.
    """
    reductions = PlatformCapacityReductionRepository(session)
    notices: list[ReductionNotice] = []
    for reduction in await reductions.claim_unnotified(limit=limit):
        notices.append(await _notice(session, reduction, nearly_over=False))
        reduction.notified_at = now
    for reduction in await reductions.claim_unwarned(now=now, ahead=warn_ahead, limit=limit):
        notices.append(await _notice(session, reduction, nearly_over=True))
        reduction.warned_at = now
    return notices


async def _notice(
    session: AsyncSession, reduction: ChannelCapacityReduction, *, nearly_over: bool
) -> ReductionNotice:
    active = await active_connections(session, reduction.tenant_id)
    return ReductionNotice(
        reduction_id=reduction.id,
        tenant_id=reduction.tenant_id,
        nearly_over=nearly_over,
        grace_ends_at=reduction.grace_ends_at,
        capacity=reduction.target_general + sum(reduction.target_typed.values()),
        active=sum(active.values()),
    )


__all__ = ["claim_reduction_notices", "due_reductions"]
