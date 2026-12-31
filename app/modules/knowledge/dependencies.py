"""What a route asks for: the knowledge bases, their settings, and room for one more document."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends

from app.modules.billing.dependencies import require_entitlement
from app.modules.billing.entitlements.entitlement_service import Entitlement
from app.modules.billing.models.billing import LimitKey
from app.modules.knowledge.services.knowledge_service import KnowledgeService
from app.modules.knowledge.services.knowledge_settings_service import KnowledgeSettingsService
from app.modules.rag.ingestion.queue import IngestionQueue
from app.modules.rag.models import EMBEDDING_DIMENSIONS
from app.modules.workspaces.dependencies import ActiveWorkspaceDep
from app.shared.http.dependencies import RedisDep, SessionDep, SettingsDep
from app.shared.openai.embedding_space import OPENAI_PROVIDER, EmbeddingSpace
from app.shared.storage.storage import build_media_storage


def get_knowledge_service(
    session: SessionDep,
    redis: RedisDep,
    workspace: ActiveWorkspaceDep,
    settings: SettingsDep,
) -> KnowledgeService:
    """Workspace-scoped, so no route can pass a tenant id of its own choosing."""
    return KnowledgeService(
        session=session,
        tenant_id=workspace.tenant.id,
        queue=IngestionQueue(redis.client),
        space=EmbeddingSpace(
            provider=OPENAI_PROVIDER,
            model=settings.openai_embedding_model,
            dimensions=EMBEDDING_DIMENSIONS,
        ),
        # Where uploaded originals are kept for re-extraction (RQ-23): the same
        # store `get_media_storage` returns.
        storage=build_media_storage(settings),
    )


KnowledgeServiceDep = Annotated[KnowledgeService, Depends(get_knowledge_service)]


def get_knowledge_settings_service(
    session: SessionDep, workspace: ActiveWorkspaceDep, settings: SettingsDep
) -> KnowledgeSettingsService:
    """Workspace-scoped retrieval switches (G9)."""
    return KnowledgeSettingsService(
        session=session, tenant_id=workspace.tenant.id, settings=settings
    )


KnowledgeSettingsDep = Annotated[KnowledgeSettingsService, Depends(get_knowledge_settings_service)]


DocumentSlotDep = Annotated[
    Entitlement,
    Depends(require_entitlement(LimitKey.KNOWLEDGE_DOCUMENTS)),
]
