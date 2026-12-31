"""What a workspace may do right now, answered even while it is suspended."""

from __future__ import annotations

from fastapi import APIRouter, Response

from app.modules.billing.api import gates_view as workspace_gates_service
from app.modules.billing.schemas.workspace_gates import WorkspaceGates
from app.modules.workspaces.dependencies import WorkspaceMembershipDep
from app.modules.workspaces.rate_limits import WorkspaceGatesRateLimit
from app.shared.http.dependencies import SessionDep, SettingsDep
from app.shared.http.route import CommittingRoute

router = APIRouter(route_class=CommittingRoute, tags=["Workspace"])


@router.get(
    "/workspace/gates",
    response_model=WorkspaceGates,
    summary="What every member may know to draw the workspace's banners",
)
async def read_workspace_gates(
    workspace: WorkspaceMembershipDep,
    session: SessionDep,
    settings: SettingsDep,
    response: Response,
    limit: WorkspaceGatesRateLimit,
) -> WorkspaceGates:
    """Open to any member, and answers for a suspended workspace too (FEB-07, ADR-194).

    Status, whether a renewal is owed, the subscription's status, the trial's
    end and two channel-capacity flags - and nothing a member may not see: no
    amount, price, invoice, card or limit. It is the one workspace route a
    suspended workspace still answers, because it is the call the suspended
    banner needs; it reads, and writes nothing.

    A revoked member gets 403 `membership_revoked`; somebody who never belonged,
    404.
    """
    response.headers["Cache-Control"] = "no-store"
    return await workspace_gates_service.read_workspace_gates(
        session, tenant=workspace.tenant, settings=settings
    )
