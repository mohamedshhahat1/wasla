"""The knowledge bases of one workspace."""

from __future__ import annotations

import uuid

from sqlalchemy import ColumnElement, and_, or_

from app.modules.knowledge.models import KnowledgeBase
from app.shared.database.keyset_pages import Page, decode_cursor, page_of
from app.shared.database.repository import TenantScopedRepository
from app.shared.exceptions import ConflictError


class KnowledgeBaseRepository(TenantScopedRepository[KnowledgeBase]):
    """Knowledge bases of one workspace."""

    model = KnowledgeBase

    def _tenant_filter(self) -> ColumnElement[bool]:
        return KnowledgeBase.tenant_id == self.tenant_id

    async def get_by_id(self, knowledge_base_id: uuid.UUID) -> KnowledgeBase | None:
        return await self._first(self._select().where(KnowledgeBase.id == knowledge_base_id))

    async def require_by_id(self, knowledge_base_id: uuid.UUID) -> KnowledgeBase:
        return await self._require(self._select().where(KnowledgeBase.id == knowledge_base_id))

    async def get_by_name(self, name: str) -> KnowledgeBase | None:
        return await self._first(self._select().where(KnowledgeBase.name == name))

    async def page(self, *, limit: int, cursor: str | None = None) -> Page[KnowledgeBase]:
        """Knowledge bases newest first, a page at a time (FX-2.4)."""
        query = self._select().order_by(KnowledgeBase.created_at.desc(), KnowledgeBase.id.desc())
        if cursor is not None:
            moment, last = decode_cursor(cursor)
            query = query.where(
                or_(
                    KnowledgeBase.created_at < moment,
                    and_(KnowledgeBase.created_at == moment, KnowledgeBase.id < last),
                )
            )
        rows = await self._all(query.limit(limit + 1))
        return page_of(rows, limit)

    async def list_all(self, *, limit: int = 50) -> list[KnowledgeBase]:
        return await self._all(self._select().order_by(KnowledgeBase.name).limit(limit))

    async def create(self, *, name: str, description: str | None = None) -> KnowledgeBase:
        """Create a knowledge base, refusing a duplicate name in this workspace.

        The unique constraint is the real guarantee; this check exists to return
        a useful message rather than a driver error.
        """
        if await self.get_by_name(name) is not None:
            raise ConflictError("A knowledge base with that name already exists.")
        return self.add(KnowledgeBase(tenant_id=self.tenant_id, name=name, description=description))


__all__ = ["KnowledgeBaseRepository"]
