"""The workspace's channel slots, and choosing what keeps them when there are fewer."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter

from app.modules.channels.api import capacity_view as channel_capacity_view
from app.modules.channels.schemas.channel_capacity import (
    ChannelCapacityRead,
    ChannelCapacitySelection,
    ChannelCapacitySelectionResult,
)
from app.modules.workspaces.dependencies import ActiveWorkspaceDep, TenantOwnerDep
from app.shared.http.dependencies import SessionDep, SettingsDep
from app.shared.http.route import CommittingRoute

router = APIRouter(route_class=CommittingRoute, prefix="/billing", tags=["billing"])


@router.get("/channel-capacity", response_model=ChannelCapacityRead)
async def read_channel_capacity(
    workspace: ActiveWorkspaceDep, session: SessionDep, settings: SettingsDep
) -> ChannelCapacityRead:
    """Channel slots in force, what takes them, and where capacity is heading (ENT-14).

    Open to any member, like the entitlements: the person about to connect a
    channel needs to see whether it fits. Includes the capacity a scheduled
    change leaves, an open reduction and its grace, what the automatic
    fallback would keep and disable, and the revision a selection names.
    """
    return await channel_capacity_view.read_channel_capacity(session, workspace.tenant.id, settings)


@router.post(
    "/channel-capacity/selection",
    response_model=ChannelCapacitySelectionResult,
    summary="Choose which channel connections to keep",
)
async def select_channel_connections(
    payload: ChannelCapacitySelection,
    workspace: TenantOwnerDep,
    session: SessionDep,
    settings: SettingsDep,
) -> ChannelCapacitySelectionResult:
    """Keep these connections; disable the rest of the active ones. Owners only (ENT-14).

    While a reduction is open the others are disabled now - never released,
    never deleted, re-enabled later when a slot is free. Before a capacity
    boundary the choice is saved and applied there, if it still fits. 404 for
    a connection that is not this workspace's; 422 for a selection that does
    not fit or keeps a channel the plan does not include; 409 for a stale
    `expected_revision` or when there is nothing to choose.
    """
    outcome = await channel_capacity_view.capacity_reductions(
        session, workspace.tenant.id, settings, datetime.now(UTC)
    ).select(payload.keep, expected_revision=payload.expected_revision, actor=workspace.user)
    return ChannelCapacitySelectionResult(
        applied=outcome.applied,
        kept=list(outcome.kept),
        disabled=list(outcome.disabled),
        capacity=await channel_capacity_view.read_channel_capacity(
            session, workspace.tenant.id, settings
        ),
    )
