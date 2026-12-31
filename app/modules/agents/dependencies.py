"""What a route asks for: the workspace's agents, and room for one more."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends

from app.modules.agents.services.agent_service import AgentService
from app.modules.agents.services.knowledge_preview import KnowledgePreviewService
from app.modules.billing.dependencies import require_entitlement
from app.modules.billing.entitlements.entitlement_service import Entitlement
from app.modules.billing.models.billing import LimitKey
from app.modules.workspaces.dependencies import ActiveWorkspaceDep
from app.shared.http.dependencies import SessionDep, SettingsDep
from app.shared.http.providers import ProviderHttpDep


def get_agent_service(
    settings: SettingsDep,
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
) -> AgentService:
    return AgentService(
        session=session,
        settings=settings,
        tenant_id=workspace.tenant.id,
    )


AgentServiceDep = Annotated[AgentService, Depends(get_agent_service)]


def get_knowledge_preview(
    session: SessionDep,
    workspace: ActiveWorkspaceDep,
    settings: SettingsDep,
    http: ProviderHttpDep,
) -> KnowledgePreviewService:
    """The admin search preview, workspace-scoped (FX-3.9)."""
    return KnowledgePreviewService(
        session=session, tenant_id=workspace.tenant.id, settings=settings, http=http
    )


KnowledgePreviewDep = Annotated[KnowledgePreviewService, Depends(get_knowledge_preview)]


AgentSlotDep = Annotated[Entitlement, Depends(require_entitlement(LimitKey.AGENTS))]
