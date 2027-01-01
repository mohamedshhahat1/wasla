"""What campaigns do when something below them changes: the answers to other modules' ports."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.public import AuditActorKind
from app.modules.campaigns.models.campaign import (
    Campaign,
    CampaignStatus,
    CampaignStopReason,
    CampaignWaitReason,
)
from app.modules.campaigns.services.campaign_service import CampaignService
from app.modules.channels.models.whatsapp import WhatsAppAccount


async def release_limit_waits(session: AsyncSession, portfolio_id: uuid.UUID) -> int:
    """Make every campaign waiting on this portfolio's limit due now (LIM-01, LIM-04).

    Across workspaces, because the limit is the portfolio's. The next sweep
    asks the ledger again under the new figure: it sends, or waits anew.
    """
    accounts = select(WhatsAppAccount.id).where(WhatsAppAccount.portfolio_id == portfolio_id)
    result = await session.execute(
        update(Campaign)
        .where(
            Campaign.account_id.in_(accounts),
            Campaign.status.in_([CampaignStatus.SCHEDULED, CampaignStatus.RUNNING]),
            Campaign.waiting_reason.in_(
                [CampaignWaitReason.DAILY_LIMIT.value, CampaignWaitReason.LIMIT_UNKNOWN.value]
            ),
        )
        .values(next_send_at=func.now())
        .execution_options(synchronize_session=False)
    )
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


async def release_quiet_waits(
    session: AsyncSession, tenant_id: uuid.UUID, *, now: datetime | None = None
) -> int:
    """Make every campaign of this workspace waiting for quiet hours due now.

    The next sweep asks the window again: it computes a new end, or sends. The
    wait itself is left for that sweep to clear or renew, so nothing here
    decides whether it is night.
    """
    moment = now or datetime.now(UTC)
    result = await session.execute(
        update(Campaign)
        .where(
            Campaign.tenant_id == tenant_id,
            Campaign.status.in_([CampaignStatus.SCHEDULED, CampaignStatus.RUNNING]),
            Campaign.waiting_reason == CampaignWaitReason.QUIET_HOURS.value,
        )
        .values(next_send_at=moment)
        .execution_options(synchronize_session=False)
    )
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


async def pause_for_suspended_subscription(session: AsyncSession, tenant_id: uuid.UUID) -> int:
    """Pause every live campaign of a workspace whose subscription is suspended (CMQ-11)."""
    return await CampaignService(session=session, tenant_id=tenant_id).pause_unserved_campaigns(
        reason=CampaignStopReason.SUBSCRIPTION_SUSPENDED,
        actor=None,
        actor_kind=AuditActorKind.SYSTEM,
    )


__all__ = ["pause_for_suspended_subscription", "release_limit_waits", "release_quiet_waits"]
