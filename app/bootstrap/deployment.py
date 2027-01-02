"""What this deployment is configured with, where a module cannot be handed it.

No module reads the environment (R12): whoever builds a service passes the settings
or the value it needs. A hook another module calls is built by nobody who holds
them, so these answer it, through the ports `wiring` fills.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.campaigns.services import campaign_results
from app.modules.channels.capacity.reduction import ChannelCapacityReductions
from app.modules.workspaces.public import OwnerNotices
from app.shared.channel import Channel
from app.shared.config.settings import get_settings


def paused_channels() -> frozenset[Channel]:
    """The channels `PAUSED_CHANNELS` stops (OMNI-031)."""
    return frozenset(Channel(name) for name in get_settings().paused_channels)


def capacity_reductions(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    default_plan_code: str | None = None,
    grace: timedelta | None = None,
) -> ChannelCapacityReductions:
    """One workspace's reductions, on this deployment's grace unless one is given (ENT-15)."""
    if grace is None:
        grace = timedelta(days=get_settings().channel_capacity_grace_days)
    return ChannelCapacityReductions(
        session,
        tenant_id=tenant_id,
        default_plan_code=default_plan_code,
        grace=grace,
    )


def owner_notices(session: AsyncSession) -> OwnerNotices:
    """The messages a workspace's owners are sent about it."""
    return OwnerNotices(session, get_settings())


def follow_up_window_margin() -> timedelta:
    """How long before the service window closes a reminder is last sent (FUS-05)."""
    return timedelta(seconds=get_settings().follow_up_window_margin_seconds)


def _reply_window() -> timedelta:
    return timedelta(seconds=get_settings().campaign_reply_attribution_seconds)


async def attribute_reply(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    contact_id: uuid.UUID,
    account_id: uuid.UUID,
    at: datetime,
) -> bool:
    """`campaign_results.attribute_reply`, within this deployment's window."""
    return await campaign_results.attribute_reply(
        session,
        tenant_id=tenant_id,
        contact_id=contact_id,
        account_id=account_id,
        at=at,
        window=_reply_window(),
    )


async def attribute_opt_out(
    session: AsyncSession, *, tenant_id: uuid.UUID, contact_id: uuid.UUID, at: datetime
) -> bool:
    """`campaign_results.attribute_opt_out`, within this deployment's window."""
    return await campaign_results.attribute_opt_out(
        session, tenant_id=tenant_id, contact_id=contact_id, at=at, window=_reply_window()
    )


__all__ = [
    "attribute_opt_out",
    "attribute_reply",
    "capacity_reductions",
    "follow_up_window_margin",
    "owner_notices",
    "paused_channels",
]
