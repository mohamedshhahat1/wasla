"""What a route asks for: campaigns, their audiences and their cost."""

from __future__ import annotations

from datetime import timedelta
from typing import Annotated

from fastapi import Depends

from app.modules.billing.entitlements.entitlement_service import EntitlementService
from app.modules.campaigns.services.campaign_planner import CampaignPlanner
from app.modules.campaigns.services.campaign_segment_service import CampaignSegmentService
from app.modules.campaigns.services.campaign_service import CampaignService
from app.modules.channels.services.messaging_limit_service import MessagingLimitService
from app.modules.workspaces.dependencies import ActiveWorkspaceDep
from app.shared.http.dependencies import SessionDep, SettingsDep


def get_campaign_service(
    settings: SettingsDep,
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
) -> CampaignService:
    """Workspace-scoped, and deliberately without a messaging service.

    Nothing reachable over the API sends a campaign message. Composing,
    targeting and scheduling are all database work; the sending happens in the
    worker, where ten thousand messages cannot hold a request open.
    """
    return CampaignService(
        session=session,
        tenant_id=workspace.tenant.id,
        # Scheduling is where a campaign's cost is committed, and the limit
        # depends on how many people it will reach.
        entitlements=EntitlementService(
            session,
            tenant_id=workspace.tenant.id,
            default_plan_code=settings.default_plan_code,
        ),
        # Reads Meta's messaging limit again before a schedule, when stale
        # (LIM-01).
        limits=MessagingLimitService(session, settings=settings),
        parameter_max_chars=settings.campaign_parameter_max_chars,
        header_media_max_files=settings.campaign_header_media_max_files,
    )


CampaignServiceDep = Annotated[CampaignService, Depends(get_campaign_service)]


def get_campaign_segment_service(
    session: SessionDep, workspace: ActiveWorkspaceDep
) -> CampaignSegmentService:
    """A workspace's saved segments (PG-06)."""
    return CampaignSegmentService(session, tenant_id=workspace.tenant.id)


CampaignSegmentServiceDep = Annotated[CampaignSegmentService, Depends(get_campaign_segment_service)]


def get_campaign_planner(
    settings: SettingsDep,
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
) -> CampaignPlanner:
    """Plans and ETAs for the active workspace's campaigns (LIM-05, PG-13)."""
    return CampaignPlanner(
        session,
        tenant_id=workspace.tenant.id,
        share=settings.campaign_portfolio_limit_share,
        cap_interval=timedelta(seconds=settings.campaign_contact_marketing_interval_seconds),
    )


CampaignPlannerDep = Annotated[CampaignPlanner, Depends(get_campaign_planner)]
