"""What campaigns do when something below them changes: the answers to other modules' ports."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.public import AuditAction, AuditActorKind, AuditTrail
from app.modules.campaigns.models.campaign import (
    Campaign,
    CampaignStatus,
    CampaignStopReason,
    CampaignWaitReason,
)
from app.modules.campaigns.repositories.campaign_repository import CampaignRepository
from app.modules.campaigns.services.campaign_lifecycle import CampaignLifecycle
from app.modules.channels.public import WhatsAppAccount
from app.shared.observability.logging import get_logger
from app.shared.observability.telemetry import record_campaign_stop

logger = get_logger(__name__)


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
    return await CampaignLifecycle(session=session, tenant_id=tenant_id).pause_unserved_campaigns(
        reason=CampaignStopReason.SUBSCRIPTION_SUSPENDED,
        actor=None,
        actor_kind=AuditActorKind.SYSTEM,
    )


async def pause_for_quality_review(
    session: AsyncSession, *, tenant_id: uuid.UUID, message_id: uuid.UUID
) -> None:
    """Pause the live campaign this message belongs to: Meta is reviewing the portfolio."""
    campaign = await CampaignRepository(session, tenant_id=tenant_id).lock_live_for_message(
        message_id
    )
    if campaign is None:
        return
    campaign.status = CampaignStatus.PAUSED
    campaign.status_reason = CampaignStopReason.META_QUALITY_REVIEW.value
    campaign.next_send_at = None
    campaign.lease_token = None
    campaign.waiting_reason = None
    campaign.resumes_at = None
    AuditTrail(session, tenant_id=tenant_id).record(
        AuditAction.CAMPAIGN_PAUSED,
        actor=None,
        actor_kind=AuditActorKind.SYSTEM,
        target_type="campaign",
        target_id=campaign.id,
        target_label=campaign.name,
        meta={"reason": CampaignStopReason.META_QUALITY_REVIEW.value},
    )
    await record_campaign_stop(CampaignStopReason.META_QUALITY_REVIEW.value)
    logger.warning(
        "campaign.paused_quality_review",
        extra={"event": "campaign.paused_quality_review", "campaign_id": str(campaign.id)},
    )


__all__ = [
    "pause_for_quality_review",
    "pause_for_suspended_subscription",
    "release_limit_waits",
    "release_quiet_waits",
]
