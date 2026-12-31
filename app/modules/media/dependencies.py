"""What a route asks for: stored files, a customer's or a campaign's."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends

from app.modules.billing.entitlements.entitlement_service import EntitlementService
from app.modules.media.library.header_files import CampaignHeaderMediaService
from app.modules.media.services.media_service import MediaService
from app.modules.workspaces.dependencies import ActiveWorkspaceDep
from app.shared.http.dependencies import SessionDep, SettingsDep
from app.shared.http.providers import MediaStorageDep


def get_campaign_header_media_service(
    settings: SettingsDep,
    session: SessionDep,
    storage: MediaStorageDep,
    workspace: ActiveWorkspaceDep,
) -> CampaignHeaderMediaService:
    """Workspace-scoped: another workspace's header file answers not found (HM-02).

    The workspace's entitlements, because an upload reserves its storage
    capacity under the workspace's lock (ADR-091).
    """
    return CampaignHeaderMediaService(
        session=session,
        tenant_id=workspace.tenant.id,
        storage=storage,
        entitlements=EntitlementService(
            session,
            tenant_id=workspace.tenant.id,
            default_plan_code=settings.default_plan_code,
        ),
    )


CampaignHeaderMediaServiceDep = Annotated[
    CampaignHeaderMediaService, Depends(get_campaign_header_media_service)
]


def get_media_service(
    settings: SettingsDep,
    session: SessionDep,
    storage: MediaStorageDep,
    workspace: ActiveWorkspaceDep,
) -> MediaService:
    """Workspace-scoped, so no route can pass a tenant id of its own choosing.

    No WhatsApp client: nothing reachable over the API downloads from Meta.
    That happens in the worker, where it cannot hold a request open.
    """
    return MediaService(
        session=session,
        tenant_id=workspace.tenant.id,
        settings=settings,
        storage=storage,
    )


MediaServiceDep = Annotated[MediaService, Depends(get_media_service)]
