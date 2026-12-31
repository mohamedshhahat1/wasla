"""What a route asks for: the workspace's usage."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends

from app.modules.usage.service import UsageService
from app.modules.workspaces.dependencies import ActiveWorkspaceDep
from app.shared.http.dependencies import SessionDep


def get_usage_service(session: SessionDep, workspace: ActiveWorkspaceDep) -> UsageService:
    """Workspace-scoped, and read-only.

    The recorder is deliberately absent: nothing a request does is metered by a
    route. Meters belong to the services that consume something, which is what
    keeps a meter in the same transaction as the work it measures (ADR-027).
    """
    return UsageService(session, tenant_id=workspace.tenant.id)


UsageServiceDep = Annotated[UsageService, Depends(get_usage_service)]
