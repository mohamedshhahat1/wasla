"""What other modules may read and record of this one's tables, a function for each need.

The repositories stay private: what is not here, nobody else can do.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.rag.models import Document, DocumentSource, DocumentStatus
from app.modules.rag.repository import (
    DocumentRepository,
    EmbeddingSpaceRepository,
    GapTopic,
    GenerationRepository,
    KnowledgeGapRepository,
)
from app.shared.database.keyset_pages import Page
from app.shared.openai.embedding_space import EmbeddingSpace


async def documents_in(
    session: AsyncSession, *, tenant_id: uuid.UUID, knowledge_base_id: uuid.UUID, limit: int = 50
) -> list[Document]:
    """The documents of a knowledge base."""
    return await DocumentRepository(session, tenant_id=tenant_id).list_for_knowledge_base(
        knowledge_base_id=knowledge_base_id, limit=limit
    )


async def require_document(
    session: AsyncSession, document_id: uuid.UUID, *, tenant_id: uuid.UUID
) -> Document:
    """This workspace's document, or a tenant-scoped miss."""
    return await DocumentRepository(session, tenant_id=tenant_id).require_by_id(document_id)


async def find_document_by_hash(
    session: AsyncSession, *, tenant_id: uuid.UUID, knowledge_base_id: uuid.UUID, content_hash: str
) -> Document | None:
    """The knowledge base's document with exactly this content, if it has one."""
    return await DocumentRepository(session, tenant_id=tenant_id).get_by_hash(
        knowledge_base_id=knowledge_base_id, content_hash=content_hash
    )


async def find_document_by_hash_in_workspace(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    content_hash: str,
    exclude_document_id: uuid.UUID | None = None,
) -> Document | None:
    """Any document of *this* workspace holding exactly this text (RQ-08)."""
    return await DocumentRepository(session, tenant_id=tenant_id).get_by_hash_in_workspace(
        content_hash=content_hash, exclude_document_id=exclude_document_id
    )


async def lock_document(
    session: AsyncSession, document_id: uuid.UUID, *, tenant_id: uuid.UUID
) -> Document | None:
    """The document, row-locked for the rest of this transaction, or None."""
    return await DocumentRepository(session, tenant_id=tenant_id).lock(document_id)


async def document_page(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    limit: int,
    cursor: str | None = None,
    knowledge_base_id: uuid.UUID | None = None,
    title: str | None = None,
    status: DocumentStatus | None = None,
    source: DocumentSource | None = None,
) -> Page[Document]:
    """Documents newest first, one page at a time, optionally filtered (FX-2.4, RV-13)."""
    return await DocumentRepository(session, tenant_id=tenant_id).page(
        limit=limit,
        cursor=cursor,
        knowledge_base_id=knowledge_base_id,
        title=title,
        status=status,
        source=source,
    )


async def count_documents(
    session: AsyncSession, knowledge_base_id: uuid.UUID, *, tenant_id: uuid.UUID
) -> int:
    """How many documents a knowledge base holds."""
    return await DocumentRepository(session, tenant_id=tenant_id).count_in_knowledge_base(
        knowledge_base_id
    )


async def find_document_by_source_key(
    session: AsyncSession, *, tenant_id: uuid.UUID, knowledge_base_id: uuid.UUID, source_key: str
) -> Document | None:
    """The knowledge base's document from this source, if it has one."""
    return await DocumentRepository(session, tenant_id=tenant_id).get_by_source_key(
        knowledge_base_id=knowledge_base_id, source_key=source_key
    )


async def similar_documents(
    session: AsyncSession, document: Document, *, tenant_id: uuid.UUID, limit: int = 20
) -> list[Document]:
    """Documents of this workspace that look like other versions of `document`."""
    return await DocumentRepository(session, tenant_id=tenant_id).similar(document, limit=limit)


async def query_space(
    session: AsyncSession, default: EmbeddingSpace, *, tenant_id: uuid.UUID
) -> EmbeddingSpace:
    """The space this workspace's searches embed in."""
    return await EmbeddingSpaceRepository(session, tenant_id=tenant_id).query_space(default)


async def original_file_keys(
    session: AsyncSession, *, tenant_id: uuid.UUID, document_id: uuid.UUID
) -> list[str]:
    """Every original file a document's generations hold in the object store."""
    return await GenerationRepository(session, tenant_id=tenant_id).original_keys(
        document_id=document_id
    )


async def gap_topics(
    session: AsyncSession, *, tenant_id: uuid.UUID, since: datetime, limit: int
) -> list[GapTopic]:
    """The most-asked unanswered questions since `since`, folded case-insensitively."""
    return await KnowledgeGapRepository(session, tenant_id=tenant_id).topics(
        since=since, limit=limit
    )


__all__ = [
    "count_documents",
    "document_page",
    "documents_in",
    "find_document_by_hash",
    "find_document_by_hash_in_workspace",
    "find_document_by_source_key",
    "gap_topics",
    "lock_document",
    "original_file_keys",
    "query_space",
    "require_document",
    "similar_documents",
]
