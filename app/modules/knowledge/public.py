"""What `knowledge` offers the other modules. Everything else here is its own business."""

from __future__ import annotations

from app.modules.knowledge.access import find_knowledge_base
from app.modules.knowledge.services.knowledge_settings_service import KnowledgeSettingsService

__all__ = [
    "KnowledgeSettingsService",
    "find_knowledge_base",
]
