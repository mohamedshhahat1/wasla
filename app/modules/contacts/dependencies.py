"""What a route asks for: the workspace's contacts."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends

from app.modules.contacts.services.contact_service import ContactService
from app.modules.contacts.services.opt_out import ConsentService
from app.modules.workspaces.dependencies import ActiveWorkspaceDep
from app.shared.http.dependencies import SessionDep


def get_contact_service(session: SessionDep, workspace: ActiveWorkspaceDep) -> ContactService:
    """Workspace-scoped, so no route can pass a tenant id of its own choosing (FEB-19)."""
    return ContactService(session=session, tenant_id=workspace.tenant.id)


ContactServiceDep = Annotated[ContactService, Depends(get_contact_service)]


def get_consent_service(session: SessionDep, workspace: ActiveWorkspaceDep) -> ConsentService:
    """Workspace-scoped, so no route can record a refusal in another workspace."""
    return ConsentService(session=session, tenant_id=workspace.tenant.id)


ConsentServiceDep = Annotated[ConsentService, Depends(get_consent_service)]
