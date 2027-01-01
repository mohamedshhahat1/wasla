"""Ending the top-ups whose period is over (ADR-113)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.public import AuditAction, AuditActorKind, AuditTrail
from app.modules.billing.models.billing import LimitKey
from app.modules.billing.models.topup import TopupEntitlement, TopupSource, TopupStatus
from app.modules.billing.repositories.topup_repository import PlatformTopupPurchaseRepository
from app.modules.billing.rules.capacity_reduction import CapacityReductionCause
from app.modules.billing.services.topup_ledger import move

# A top-up paid for and not granted this long is worth an alert: it is always
# an open incident, and one sitting for an hour means nobody has picked it up.
TOPUP_STUCK_AFTER: Final = timedelta(hours=1)


@dataclass(frozen=True, slots=True)
class ExpiredTopups:
    """What one batch ended, and what has to be judged or counted once it commits."""

    keys: list[str]
    boundaries: dict[uuid.UUID, CapacityReductionCause]
    stuck: dict[TopupEntitlement, int]


async def expire_topups(session: AsyncSession, *, now: datetime, limit: int) -> ExpiredTopups:
    """Mark one batch of granted top-ups past `expires_at` as expired.

    Deletes nothing - a capacity the workspace still uses beyond its plan simply
    leaves it over its limit. Also counts paid-but-ungranted purchases older than
    an hour, for the stuck alert.

    A channel slot under refund review keeps its status - the operator's decision
    is still owed - and only its end is recorded, so its workspace's capacity
    boundary is judged like any other's (ENT-15).
    """
    purchases = PlatformTopupPurchaseRepository(session)
    expired = await purchases.claim_expired(now=now, limit=limit)
    for purchase in expired:
        if purchase.status is not TopupStatus.REFUND_REVIEW:
            move(purchase, TopupStatus.EXPIRED)
        purchase.ended_at = purchase.expires_at
        AuditTrail(session, tenant_id=purchase.tenant_id).record(
            AuditAction.BILLING_TOPUP_EXPIRED,
            actor=None,
            actor_kind=AuditActorKind.SYSTEM,
            target_type="topup_purchase",
            target_id=purchase.id,
            target_label=purchase.product_code,
            meta={
                "entitlement_key": purchase.entitlement_key.value,
                "quantity": purchase.quantity,
                "source": purchase.source.value,
                "expires_at": purchase.expires_at.isoformat(),
                "status": purchase.status.value,
            },
        )
    keys = [purchase.entitlement_key.value for purchase in expired]
    # Channel slots ending are a capacity boundary for their workspace
    # (ENT-15), judged once the expiry has committed.
    boundaries: dict[uuid.UUID, CapacityReductionCause] = {}
    for purchase in expired:
        if purchase.entitlement_key.limit_key is LimitKey.CHANNEL_CONNECTIONS:
            boundaries.setdefault(
                purchase.tenant_id,
                (
                    CapacityReductionCause.GRANT_EXPIRED
                    if purchase.source is TopupSource.PLATFORM_GRANT
                    else CapacityReductionCause.TOPUP_EXPIRED
                ),
            )
    stuck = await purchases.stuck(paid_before=now - TOPUP_STUCK_AFTER) if not expired else {}
    return ExpiredTopups(keys=keys, boundaries=boundaries, stuck=stuck)


__all__ = ["TOPUP_STUCK_AFTER", "ExpiredTopups", "expire_topups"]
