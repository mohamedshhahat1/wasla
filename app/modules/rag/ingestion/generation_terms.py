"""Why a generation is built, and what a replacement one carries."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from app.modules.rag.models import DocumentSource

TRIGGER_SUBMITTED: Final = "submitted"
TRIGGER_RESUBMITTED: Final = "resubmitted"
TRIGGER_REINDEX: Final = "reindex"
TRIGGER_STALE_EMBEDDING: Final = "stale_embedding"
TRIGGER_MIGRATED: Final = "migrated"
# A new version of the document's content (RQ-06): the generation carries it.
TRIGGER_REPLACED: Final = "replaced"
# A shadow generation, built in an embedding-model switch's target space (RQ-25).
TRIGGER_SHADOW: Final = "embedding_switch"
GENERATION_TRIGGERS: Final = frozenset(
    {
        TRIGGER_SUBMITTED,
        TRIGGER_RESUBMITTED,
        TRIGGER_REINDEX,
        TRIGGER_STALE_EMBEDDING,
        TRIGGER_MIGRATED,
        TRIGGER_REPLACED,
        TRIGGER_SHADOW,
    }
)


@dataclass(frozen=True, slots=True)
class Snapshot:
    """The content and metadata a replacement generation carries (RQ-06)."""

    content: str
    content_hash: str
    title: str
    filename: str | None
    media_type: str | None
    byte_size: int
    source: DocumentSource
    extraction_warnings: dict[str, int] | None = None
    original_object_key: str | None = None


__all__ = [
    "GENERATION_TRIGGERS",
    "TRIGGER_MIGRATED",
    "TRIGGER_REINDEX",
    "TRIGGER_REPLACED",
    "TRIGGER_RESUBMITTED",
    "TRIGGER_SHADOW",
    "TRIGGER_STALE_EMBEDDING",
    "TRIGGER_SUBMITTED",
    "Snapshot",
]
