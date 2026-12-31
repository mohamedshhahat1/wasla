"""What a route asks for: the workspace's follow-ups."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends

from app.modules.follow_ups.services.follow_up_service import FollowUpService
from app.modules.workspaces.dependencies import ActiveWorkspaceDep
from app.shared.http.dependencies import SessionDep, SettingsDep


def get_follow_up_service(
    settings: SettingsDep,
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
) -> FollowUpService:
    """Workspace-scoped, so no route can pass a tenant id of its own choosing.

    Settings are supplied even though no route dispatches a follow-up, so the
    service a request holds is the same one the worker holds.
    """
    return FollowUpService(
        session=session,
        tenant_id=workspace.tenant.id,
        settings=settings,
    )


FollowUpServiceDep = Annotated[FollowUpService, Depends(get_follow_up_service)]
