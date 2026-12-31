"""What a route asks for: the inbox, its read state, and sending."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends

from app.modules.channels.dependencies import ChannelRegistryDep
from app.modules.conversations.services.inbox_service import InboxService
from app.modules.conversations.services.messaging_service import MessagingService
from app.modules.conversations.services.read_state_service import ReadStateService
from app.modules.workspaces.dependencies import ActiveWorkspaceDep
from app.shared.http.dependencies import SessionDep, SettingsDep


def get_inbox_service(session: SessionDep, workspace: ActiveWorkspaceDep) -> InboxService:
    """Workspace-scoped, so no route can pass a tenant id of its own choosing."""
    return InboxService(session=session, tenant_id=workspace.tenant.id)


InboxServiceDep = Annotated[InboxService, Depends(get_inbox_service)]


def get_read_state_service(session: SessionDep, workspace: ActiveWorkspaceDep) -> ReadStateService:
    """The team's read positions in the active workspace (UR, ADR-198)."""
    return ReadStateService(session=session, tenant_id=workspace.tenant.id)


ReadStateServiceDep = Annotated[ReadStateService, Depends(get_read_state_service)]


def get_messaging_service(
    settings: SettingsDep,
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
    channels: ChannelRegistryDep,
) -> MessagingService:
    return MessagingService(
        session=session,
        settings=settings,
        tenant_id=workspace.tenant.id,
        channels=channels,
    )


MessagingServiceDep = Annotated[MessagingService, Depends(get_messaging_service)]
