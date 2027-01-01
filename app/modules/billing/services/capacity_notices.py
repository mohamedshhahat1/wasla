"""Channel capacity coming down: who judges it, and who is told (ENT-14).

The judging is the channels' own (`ports.CapacityReductions`); what belongs here
is the grace a workspace gets to choose its connections, and the notices its
owners receive about it.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Final

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.billing import ports
from app.modules.billing.entitlements.channel_fit import needs_reduction
from app.modules.billing.entitlements.entitlement_service import EntitlementService
from app.modules.billing.repositories.billing_repository import PlatformSubscriptionRepository
from app.modules.notifications.public import EmailTemplate
from app.modules.workspaces.public import OwnerNotices, find_workspace
from app.shared.config.settings import Settings

# How far ahead of an automatic fallback its owners are warned (ENT-14).
CAPACITY_WARNING_AHEAD: Final = timedelta(hours=48)


def capacity_grace(settings: Settings) -> timedelta:
    """How long a workspace has to choose its connections (ENT-14)."""
    return timedelta(days=settings.channel_capacity_grace_days)


def reductions_for(
    session: AsyncSession, settings: Settings, *, tenant_id: uuid.UUID
) -> ports.CapacityReductions:
    """The judge of one workspace's capacity boundaries."""
    return ports.capacity_reductions()(
        session,
        tenant_id=tenant_id,
        default_plan_code=settings.default_plan_code,
        grace=capacity_grace(settings),
    )


class CapacityNotices:
    """Tells owners, on the caller's session, about capacity coming down."""

    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self._session = session
        self._settings = settings
        self._grace = capacity_grace(settings)

    async def enqueue_due(self, *, now: datetime, limit: int) -> int:
        """Tell owners about capacity coming down: ahead, at the boundary, and 48 h before.

        Through the email outbox, once per event and owner whatever the number
        of passes: a scheduled change their connections will not fit, a grace
        that began, and the warning before the automatic fallback (ENT-14).
        """
        sent = 0
        notices = OwnerNotices(self._session, self._settings)
        for notice in await ports.claim_reduction_notices()(
            self._session, now=now, warn_ahead=CAPACITY_WARNING_AHEAD, limit=limit
        ):
            tenant = await find_workspace(self._session, notice.tenant_id)
            context = {
                "workspace_name": tenant.name if tenant is not None else "your workspace",
                "grace_ends_at": notice.grace_ends_at.date().isoformat(),
            }
            if notice.nearly_over:
                template = EmailTemplate.CHANNEL_CAPACITY_REDUCTION_WARNING
                prefix = f"capacity-reduction-warning:{notice.reduction_id}"
            else:
                template = EmailTemplate.CHANNEL_CAPACITY_REDUCTION_STARTED
                prefix = f"capacity-reduction-started:{notice.reduction_id}"
                context |= {"capacity": str(notice.capacity), "active": str(notice.active)}
            await notices.enqueue(
                tenant_id=notice.tenant_id,
                template=template,
                idempotency_prefix=prefix,
                context=context,
            )
            sent += 1
        sent += await self._scheduled_misfits(notices, limit=limit)
        return sent

    async def _scheduled_misfits(self, notices: OwnerNotices, *, limit: int) -> int:
        """Owners whose scheduled change will not hold their connections, told once per change."""
        sent = 0
        scheduled = await PlatformSubscriptionRepository(self._session).with_scheduled_change(
            limit=limit
        )
        for subscription in scheduled:
            entitlements = EntitlementService(
                self._session,
                tenant_id=subscription.tenant_id,
                default_plan_code=self._settings.default_plan_code,
            )
            ahead = await entitlements.scheduled_channel_capacity()
            active = await entitlements.active_connections()
            if ahead is None or not needs_reduction(ahead, active):
                continue
            tenant = await find_workspace(self._session, subscription.tenant_id)
            queued = await notices.enqueue(
                tenant_id=subscription.tenant_id,
                template=EmailTemplate.CHANNEL_CAPACITY_SCHEDULED,
                idempotency_prefix=(
                    f"capacity-scheduled:{subscription.id}:{subscription.scheduled_plan_version_id}"
                ),
                context={
                    "workspace_name": tenant.name if tenant is not None else "your workspace",
                    "effective_at": subscription.current_period_end.date().isoformat(),
                    "capacity": str(ahead.total) if ahead.total is not None else "unlimited",
                    "active": str(sum(active.values())),
                    "grace_days": str(self._grace.days),
                },
            )
            sent += 1 if queued else 0
        return sent


__all__ = ["CAPACITY_WARNING_AHEAD", "CapacityNotices", "capacity_grace", "reductions_for"]
