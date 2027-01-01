"""What other modules may read and record of this one's tables, a function for each need.

The repositories stay private: what is not here, nobody else can do.
"""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.knowledge.models import KnowledgeBase
from app.modules.knowledge.repository import KnowledgeBaseRepository


async def find_knowledge_base(
    session: AsyncSession, knowledge_base_id: uuid.UUID, *, tenant_id: uuid.UUID
) -> KnowledgeBase | None:
    """One of this workspace's knowledge bases, if it is one."""
    return await KnowledgeBaseRepository(session, tenant_id=tenant_id).get_by_id(knowledge_base_id)


__all__ = ["find_knowledge_base"]
