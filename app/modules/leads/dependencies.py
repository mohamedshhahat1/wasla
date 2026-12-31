"""What a route asks for: the workspace's leads."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends

from app.modules.leads.service import LeadService
from app.modules.workspaces.dependencies import ActiveWorkspaceDep
from app.shared.http.dependencies import SessionDep


def get_lead_service(session: SessionDep, workspace: ActiveWorkspaceDep) -> LeadService:
    """Workspace-scoped, so no route can pass a tenant id of its own choosing."""
    return LeadService(session=session, tenant_id=workspace.tenant.id)


LeadServiceDep = Annotated[LeadService, Depends(get_lead_service)]
