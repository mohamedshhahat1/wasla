"""What a route asks for: the workspace's follow-ups."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends

from app.modules.follow_ups.services.follow_up_cancelling import FollowUpCancelling
from app.modules.follow_ups.services.follow_up_scheduling import FollowUpScheduling
from app.modules.workspaces.dependencies import ActiveWorkspaceDep
from app.shared.http.dependencies import SessionDep, SettingsDep


def get_follow_up_scheduling(
    settings: SettingsDep,
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
) -> FollowUpScheduling:
    """Workspace-scoped, so no route can pass a tenant id of its own choosing."""
    return FollowUpScheduling(session=session, tenant_id=workspace.tenant.id, settings=settings)


def get_follow_up_cancelling(
    session: SessionDep, workspace: ActiveWorkspaceDep
) -> FollowUpCancelling:
    """Workspace-scoped, for the same reason."""
    return FollowUpCancelling(session=session, tenant_id=workspace.tenant.id)


FollowUpSchedulingDep = Annotated[FollowUpScheduling, Depends(get_follow_up_scheduling)]
FollowUpCancellingDep = Annotated[FollowUpCancelling, Depends(get_follow_up_cancelling)]
