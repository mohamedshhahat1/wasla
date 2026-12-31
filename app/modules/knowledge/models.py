"""The knowledge base a document belongs to."""

from __future__ import annotations

from sqlalchemy import Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.database.base import Base, TenantScopedMixin, TimestampMixin, UUIDPrimaryKeyMixin


class KnowledgeBase(Base, UUIDPrimaryKeyMixin, TenantScopedMixin, TimestampMixin):
    """A named collection of documents belonging to one workspace.

    Exists so a workspace can keep its sales material apart from its support
    policies. An agent's `search_knowledge` grant may be scoped to some of them
    (RQ-18); only the default agent answers customers today, so a scope takes
    effect for every turn once routing exists. A workspace that does not care
    keeps one and never thinks about it again.
    """

    __tablename__ = "knowledge_bases"
    # Restated, not inherited: see TenantScopedMixin.
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_knowledge_bases_tenant_id_name"),
        # The target of the composite foreign keys from `documents` and
        # `document_chunks` (ADR-100). See `Contact` for why a redundant-looking
        # unique constraint is load-bearing.
        UniqueConstraint("tenant_id", "id", name="uq_knowledge_bases_tenant_id_id"),
        Index("ix_knowledge_bases_tenant_id", "tenant_id"),
    )

    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(String(500), nullable=True)
