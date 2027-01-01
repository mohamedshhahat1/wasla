"""The one writer of a workspace's documents and their indexing generations.

`KnowledgeService` decides what an upload is - accepted, a repeat, a new version,
refused - keeps its original file and audits what people do. What that means for
the rows is written here, and the indexer next door is the only other writer of
them. So which state a document or a generation may be in has one owner.

Nothing here ends a transaction. Everything is staged on the caller's session;
the job that wakes a worker is published only once that session commits.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final

from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.rag.ingestion.generation_terms import (
    TRIGGER_REPLACED,
    TRIGGER_SHADOW,
    TRIGGER_SUBMITTED,
    Snapshot,
)
from app.modules.rag.ingestion.queue import IngestionJob, IngestionQueue
from app.modules.rag.models import (
    Document,
    DocumentIndexGeneration,
    DocumentStatus,
    GenerationState,
)
from app.modules.rag.repository import (
    DocumentChunkRepository,
    DocumentRepository,
    GenerationRepository,
)
from app.shared.database.after_commit import defer
from app.shared.observability.logging import get_logger
from app.shared.observability.telemetry import record_replacement

logger = get_logger(__name__)

# A failed generation that a newer replacement ended before it ran (RQ-06, D2).
REPLACED_CODE: Final = "replaced"
# A switch's shadow set aside for a re-index of the served version (RQ-25).
SHADOW_PREEMPTED_CODE: Final = "shadow_preempted"


@dataclass(frozen=True, slots=True)
class Replacement:
    """The generation that carries a new version, and the attempt it ended, if any."""

    generation: DocumentIndexGeneration
    cancelled: DocumentIndexGeneration | None = None


class DocumentRegistry:
    """Writes one workspace's documents, and asks for them to be indexed."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        queue: IngestionQueue | None = None,
    ) -> None:
        self._session = session
        self._tenant_id = tenant_id
        # Optional so the ingestion worker, which is on the other end of this
        # queue, can use the service without holding a handle to it.
        self._queue = queue
        self._documents = DocumentRepository(session, tenant_id=tenant_id)
        self._generations = GenerationRepository(session, tenant_id=tenant_id)
        self._chunks = DocumentChunkRepository(session, tenant_id=tenant_id)

    async def register(
        self,
        version: Snapshot,
        *,
        knowledge_base_id: uuid.UUID,
        source_key: str | None,
        valid_from: datetime | None,
        valid_until: datetime | None,
        supersedes_document_id: uuid.UUID | None,
    ) -> Document:
        """Write a new document, in a savepoint of its own.

        The savepoint is what lets a caller answer the `IntegrityError` of a
        document that appeared meanwhile: only the insert is undone.
        """
        async with self._session.begin_nested():
            document = self._documents.create(
                knowledge_base_id=knowledge_base_id,
                title=version.title,
                content_hash=version.content_hash,
                source=version.source,
                filename=version.filename,
                media_type=version.media_type,
                byte_size=version.byte_size,
                content=version.content,
            )
            document.extraction_warnings = version.extraction_warnings
            document.source_key = source_key
            document.valid_from = valid_from
            document.valid_until = valid_until
            document.supersedes_document_id = supersedes_document_id
            await self._session.flush()
        return document

    async def index_first(
        self, document: Document, *, original_object_key: str | None
    ) -> DocumentIndexGeneration:
        """Ask for a new document's first generation."""
        generation = self._generations.create(
            document_id=document.id, number=1, trigger=TRIGGER_SUBMITTED
        )
        generation.original_object_key = original_object_key
        await self._session.flush()
        self._enqueue(document.id)
        return generation

    async def replace(self, document: Document, version: Snapshot) -> Replacement:
        """Ask for a generation that carries a new version of the document (RQ-06).

        The document keeps its text, its hash and what it serves until that
        generation publishes. An attempt under way for the old text is ended.
        """
        outstanding = await self._generations.in_flight(document_id=document.id, lock=True)
        if outstanding is not None:
            # Pending: it never runs. Processing: its claim token goes, so the
            # worker holding it finds the claim gone at publish and writes
            # nothing (the fencing every late worker already meets).
            await self._end_attempt(
                outstanding,
                code=REPLACED_CODE,
                error="Replaced by a newer version before it was indexed.",
            )
            await record_replacement("cancelled")
        generation = await self._start(document, trigger=TRIGGER_REPLACED, snapshot=version)
        return Replacement(generation=generation, cancelled=outstanding)

    async def request_index(
        self, document: Document, *, trigger: str, only_after_failure: bool
    ) -> DocumentIndexGeneration | None:
        """The generation that will index this document next, creating it if needed.

        An outstanding one is returned as it is, and re-enqueued if it is only
        waiting - a job lost to a Redis outage is recovered here as well as by
        the sweep, and a duplicate job costs one short claim transaction, never
        a provider call. A document already serving, when only a failure should
        start a new attempt, is left alone.
        """
        outstanding = await self._generations.in_flight(document_id=document.id, lock=True)
        if outstanding is not None and outstanding.trigger == TRIGGER_SHADOW:
            if only_after_failure:
                return await self._generations.latest(document_id=document.id)
            # A switch's shadow holds the one in-flight slot; a person asking
            # for a re-index of the served version comes first (RQ-25). The
            # builder makes the shadow again once this one publishes.
            await self._end_attempt(
                outstanding,
                code=SHADOW_PREEMPTED_CODE,
                error="Set aside for a re-index of the served version.",
            )
            outstanding = None
        if outstanding is not None:
            if outstanding.state is GenerationState.PENDING:
                self._enqueue(document.id)
            return outstanding

        latest = await self._generations.latest(document_id=document.id)
        if only_after_failure and (latest is None or latest.state is not GenerationState.FAILED):
            return latest
        return await self._start(document, trigger=trigger)

    async def remove(self, document: Document) -> None:
        """Delete a document with its generations and every chunk of them."""
        await self._chunks.clear_for_document(document_id=document.id)
        await self._session.delete(document)
        await self._session.flush()

    async def _end_attempt(
        self, generation: DocumentIndexGeneration, *, code: str, error: str
    ) -> None:
        generation.state = GenerationState.FAILED
        generation.claim_token = None
        generation.claimed_at = None
        generation.next_retry_at = None
        generation.last_error_code = code
        generation.error = error
        generation.last_error_at = datetime.now(UTC)
        await self._session.flush()

    async def _start(
        self, document: Document, *, trigger: str, snapshot: Snapshot | None = None
    ) -> DocumentIndexGeneration:
        generation = self._generations.create(
            document_id=document.id,
            number=await self._generations.next_number(document_id=document.id),
            trigger=trigger,
            snapshot=snapshot,
        )
        if document.status is not DocumentStatus.READY:
            document.status = DocumentStatus.PENDING
            document.error = None
        await self._session.flush()
        self._enqueue(document.id)
        return generation

    def _enqueue(self, document_id: uuid.UUID) -> None:
        """Ask a worker to index this document, once this transaction has committed.

        Deferred, never published here (RGM-16): a job published inside the
        transaction could be claimed before the generation it names is visible -
        the worker then fails "not found" and retries - and a request that rolls
        back after the publish would leave a job for a document that never
        existed. `app.shared.database.after_commit` runs `_publish` after the commit of the
        request (`CommittingRoute`) or of the unit of work (`Database.session`),
        and drops it on a rollback.
        """
        if self._queue is None:
            return
        queue, tenant_id = self._queue, self._tenant_id

        async def publish() -> None:
            await _publish(queue, IngestionJob(tenant_id=tenant_id, document_id=document_id))

        defer(self._session, publish)


async def _publish(queue: IngestionQueue, job: IngestionJob) -> bool:
    """Hand a committed generation's job to Redis. Returns whether it was queued.

    A queue failure is logged and swallowed, not raised. The generation is
    already committed as pending, which is the truth: it exists and is not yet
    searchable. Failing the request instead would discard a document the
    customer successfully uploaded because Redis was briefly unavailable, and
    `IngestionRecoveryWorker` re-publishes anything committed and never queued
    (EQ-02, EQ-03).
    """
    try:
        await queue.enqueue(job)
    except RedisError:
        logger.warning(
            "knowledge.enqueue_failed",
            extra={"document_id": str(job.document_id)},
        )
        return False
    return True


def update_document_metadata(
    document: Document, *, title: str | None, filename: str | None, media_type: str | None
) -> list[str]:
    """Apply a changed title, filename or media type. Returns the names of what changed."""
    changed: list[str] = []
    if title is not None and title.strip() != document.title:
        document.title = title.strip()
        changed.append("title")
    if filename is not None and filename != document.filename:
        document.filename = filename
        changed.append("filename")
    if media_type is not None and media_type != document.media_type:
        document.media_type = media_type
        changed.append("media_type")
    return sorted(changed)


def store_normalised_text(
    document: Document, *, text: str, content_hash: str, warnings: dict[str, int]
) -> None:
    """Rewrite a document's stored text as `for_storage` text, for the back-fill."""
    document.content = text
    document.content_hash = content_hash
    if warnings:
        document.extraction_warnings = warnings


def note_extraction_warnings(document: Document, warnings: dict[str, int]) -> None:
    """Record what a second look at a document's text flagged."""
    document.extraction_warnings = warnings


def assign_source_key(document: Document, source_key: str) -> None:
    """Give a document from before stable identities the key its filename derives to (RQ-07)."""
    document.source_key = source_key


__all__ = [
    "REPLACED_CODE",
    "SHADOW_PREEMPTED_CODE",
    "DocumentRegistry",
    "Replacement",
    "assign_source_key",
    "note_extraction_warnings",
    "store_normalised_text",
    "update_document_metadata",
]
