"""What a route asks for: a workspace's report, or the platform's."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends

from app.modules.reporting.platform.platform_analytics import PlatformAnalyticsService
from app.modules.reporting.service import AnalyticsService
from app.modules.workspaces.dependencies import ActiveWorkspaceDep
from app.shared.http.dependencies import SessionDep


def get_analytics_service(
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
) -> AnalyticsService:
    """Workspace-scoped reporting. Recording happens in the services that act."""
    return AnalyticsService(session, tenant_id=workspace.tenant.id)


AnalyticsServiceDep = Annotated[AnalyticsService, Depends(get_analytics_service)]


def get_platform_analytics_service(session: SessionDep) -> PlatformAnalyticsService:
    """Cross-tenant reporting, and the only service here built without a workspace.

    Nothing narrows it, by design: it is the platform view. The routes that use
    it are guarded by the platform-role dependency below, which is a property of
    the user rather than of a membership.
    """
    return PlatformAnalyticsService(session)


PlatformAnalyticsServiceDep = Annotated[
    PlatformAnalyticsService,
    Depends(get_platform_analytics_service),
]
