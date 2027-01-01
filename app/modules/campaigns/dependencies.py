"""What a route asks for: campaigns, their audiences and their cost."""

from __future__ import annotations

from datetime import timedelta
from typing import Annotated

from fastapi import Depends

from app.modules.billing.public import EntitlementService
from app.modules.campaigns.services.campaign_audience import CampaignAudience
from app.modules.campaigns.services.campaign_composition import CampaignComposition
from app.modules.campaigns.services.campaign_lifecycle import CampaignLifecycle
from app.modules.campaigns.services.campaign_planner import CampaignPlanner
from app.modules.campaigns.services.campaign_reports import CampaignReports
from app.modules.campaigns.services.campaign_segment_service import CampaignSegmentService
from app.modules.campaigns.services.campaign_test_sending import CampaignTestSending
from app.modules.channels.public import MessagingLimitService
from app.modules.workspaces.dependencies import ActiveWorkspaceDep
from app.shared.http.dependencies import SessionDep, SettingsDep


def get_campaign_reports(
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
) -> CampaignReports:
    """The active workspace's campaigns, for reading."""
    return CampaignReports(
        session=session,
        tenant_id=workspace.tenant.id,
    )


CampaignReportsDep = Annotated[CampaignReports, Depends(get_campaign_reports)]


def get_campaign_composition(
    settings: SettingsDep,
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
) -> CampaignComposition:
    """The active workspace's drafts."""
    return CampaignComposition(
        session=session,
        tenant_id=workspace.tenant.id,
        parameter_max_chars=settings.campaign_parameter_max_chars,
        header_media_max_files=settings.campaign_header_media_max_files,
    )


CampaignCompositionDep = Annotated[CampaignComposition, Depends(get_campaign_composition)]


def get_campaign_audience(
    settings: SettingsDep,
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
) -> CampaignAudience:
    """Who the active workspace's campaigns go to."""
    return CampaignAudience(
        session=session,
        tenant_id=workspace.tenant.id,
        parameter_max_chars=settings.campaign_parameter_max_chars,
    )


CampaignAudienceDep = Annotated[CampaignAudience, Depends(get_campaign_audience)]


def get_campaign_test_sending(
    settings: SettingsDep,
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
) -> CampaignTestSending:
    """A campaign's message, sent to one person the caller chose."""
    return CampaignTestSending(
        session=session,
        tenant_id=workspace.tenant.id,
        parameter_max_chars=settings.campaign_parameter_max_chars,
    )


CampaignTestSendingDep = Annotated[CampaignTestSending, Depends(get_campaign_test_sending)]


def get_campaign_lifecycle(
    settings: SettingsDep,
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
) -> CampaignLifecycle:
    """Scheduling, pausing and cancelling, and deliberately nothing that sends.

    Nothing reachable over the API sends a campaign to its audience. Composing,
    targeting and scheduling are all database work; the sending happens in the
    worker, where ten thousand messages cannot hold a request open.
    """
    return CampaignLifecycle(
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
    )


CampaignLifecycleDep = Annotated[CampaignLifecycle, Depends(get_campaign_lifecycle)]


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
