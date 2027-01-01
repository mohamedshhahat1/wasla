"""Knowledge base administration endpoints.

Every route is workspace-scoped through the active workspace dependency, so a
knowledge base or document id belonging to another workspace answers not-found.

Reading is open to any member: the people staffing an inbox need to see what
their agents can answer from. Writing is restricted to administrators, because a
document added here is something the AI will state to customers as fact, which
is an authority ordinary members should not hold.

Submitting a document does not ingest it. The response reports a `pending`
document and ingestion happens in the background, because extraction, chunking
and embedding call a provider and no HTTP request should wait on that.

**An updated document is replaced, never duplicated** (RQ-06): `PUT
/documents/{id}/content` - or a submission whose source key already exists, with
`replace=true` - indexes the new version beside the old one and swaps them in
one transaction. Listings page by cursor (`next_cursor`, or the `X-Next-Cursor`
header on the two routes that predate it and still answer a bare list).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, File, Form, Query, Response, UploadFile, status

from app.modules.agents.dependencies import KnowledgePreviewDep
from app.modules.agents.services.knowledge_preview import KnowledgePreview
from app.modules.billing.dependencies import EntitlementServiceDep
from app.modules.billing.models.billing import LimitKey
from app.modules.knowledge.dependencies import KnowledgeServiceDep, KnowledgeSettingsDep
from app.modules.knowledge.schemas import (
    MAX_DOCUMENT_TITLE_LENGTH,
    CandidateRead,
    DocumentCreateRequest,
    DocumentRead,
    DocumentReplaceRequest,
    DocumentSubmission,
    KnowledgeBaseCreateRequest,
    KnowledgeBaseRead,
    KnowledgeBaseUpdateRequest,
    KnowledgeGapRead,
    KnowledgeGapReport,
    KnowledgeLimitsRead,
    KnowledgeSettingsRead,
    KnowledgeSettingsUpdate,
    PassageRead,
    SearchRequest,
    SearchResponse,
    SourceLimitRead,
)
from app.modules.rag.access import gap_topics
from app.modules.rag.ingestion import document_formats
from app.modules.rag.models import DocumentSource, DocumentStatus
from app.modules.workspaces.dependencies import ActiveWorkspaceDep, TenantAdminDep
from app.shared.documents import limits as document_limits
from app.shared.exceptions import NotFoundError
from app.shared.http.dependencies import SessionDep, SettingsDep
from app.shared.http.pagination import CursorPage
from app.shared.http.route import CommittingRoute
from app.shared.http.uploads import UPLOAD_CHUNK_BYTES
from app.shared.text.text import StorableText

router = APIRouter(route_class=CommittingRoute, prefix="/knowledge", tags=["knowledge"])

LimitQuery = Annotated[int, Query(ge=1, le=100)]
CursorQuery = Annotated[str | None, Query(max_length=200)]
NEXT_CURSOR_HEADER = "X-Next-Cursor"


@router.get("/limits", response_model=KnowledgeLimitsRead)
async def read_knowledge_limits(
    workspace: ActiveWorkspaceDep, settings: SettingsDep
) -> KnowledgeLimitsRead:
    """What a document may be: per format its extensions, media type and size (FEB-38).

    Read from the same objects the upload checks, so a screen never sends a
    file the server would refuse for its type or size. Open to any member; it
    holds nothing of the workspace.
    """
    return KnowledgeLimitsRead(
        sources=[
            SourceLimitRead(
                source=source,
                extensions=list(document_formats.upload_extensions(source)),
                media_types=[document_formats.MEDIA_TYPES[source]],
                max_bytes=document_formats.max_upload_bytes(source),
            )
            for source in DocumentSource
        ],
        max_request_bytes=settings.max_document_request_bytes,
        max_pdf_pages=document_limits.MAX_PDF_PAGES,
        max_characters=document_limits.MAX_SUBMITTED_CHARACTERS,
        max_title_length=MAX_DOCUMENT_TITLE_LENGTH,
    )


def search_response(preview: KnowledgePreview) -> SearchResponse:
    """The preview as the route answers it."""
    found = preview.found
    passages = [
        PassageRead(
            source=index,
            document_id=passage.document_id,
            document_title=passage.document_title,
            section=passage.heading_path,
            content=passage.content,
            distance=round(passage.distance, 4),
            channels=list(passage.channels),
            chunk_ordinals=list(passage.ordinals),
            updated_at=passage.updated_at,
        )
        for index, passage in enumerate(found.passages, start=1)
    ]
    diagnostics = found.diagnostics
    return SearchResponse(
        passages=passages,
        is_empty=found.is_empty,
        match=found.match,
        best_distance=(
            round(diagnostics.best_distance, 4)
            if diagnostics and diagnostics.best_distance is not None
            else None
        ),
        candidates=dict(diagnostics.candidates) if diagnostics else {},
        dropped=dict(diagnostics.dropped) if diagnostics else {},
        rerank=diagnostics.rerank if diagnostics else "disabled",
        decisions=[
            CandidateRead(
                document_id=decision.document_id,
                document_title=decision.document_title,
                chunk_ordinal=decision.ordinal,
                distance=round(decision.distance, 4),
                channels=list(decision.channels),
                outcome=decision.outcome,
            )
            for decision in (diagnostics.decisions if diagnostics else ())
        ],
        duplicate_version_warnings=list(preview.duplicate_version_warnings),
        model_context=found.as_context(),
    )


@router.post("/search", response_model=SearchResponse)
async def preview_search(
    body: SearchRequest,
    preview: KnowledgePreviewDep,
    admin: TenantAdminDep,
) -> SearchResponse:
    """Run the search an agent of this workspace would run, and show the working (FX-3.9).

    The same service, the same predicates, the same policy the workspace's
    answering agent searches under - its scope included - and the same JSON the
    model would read. Every candidate is listed with what became of it, so an
    administrator can see why a document was not used. Admins only, like every
    knowledge write: the preview reads every knowledge base of the workspace.
    Metered like a search: it costs an embedding call.
    """
    return search_response(
        await preview.search(
            query=body.query,
            alternate_query=body.alternate_query,
            top_k=body.top_k,
            knowledge_base_id=body.knowledge_base_id,
        )
    )


@router.get("/gaps", response_model=KnowledgeGapReport)
async def knowledge_gaps(
    session: SessionDep,
    settings: SettingsDep,
    admin: TenantAdminDep,
    days: Annotated[int, Query(ge=1, le=90)] = 30,
    limit: LimitQuery = 50,
) -> KnowledgeGapReport:
    """What customers asked that the workspace's documents did not answer (RQ-27).

    The queries the agent searched with and found nothing for - never a
    customer's message - most-asked first, with when each was last asked.
    Administrators only. `404` while `RAG_GAP_REPORT_ENABLED` is off, which is
    the default until the Privacy audit has reviewed it.
    """
    if not settings.rag_gap_report_enabled:
        raise NotFoundError(
            "The knowledge-gap report is not enabled.",
            error_code="knowledge_gap_report_disabled",
        )
    topics = await gap_topics(
        session,
        since=datetime.now(UTC) - timedelta(days=days),
        limit=limit,
        tenant_id=admin.tenant.id,
    )
    return KnowledgeGapReport(
        days=days,
        gaps=[
            KnowledgeGapRead(
                query=topic.query,
                language=topic.language,
                searches=topic.searches,
                best_distance=topic.best_distance,
                last_asked_at=topic.last_asked_at,
            )
            for topic in topics
        ],
    )


@router.get("/settings", response_model=KnowledgeSettingsRead)
async def get_knowledge_settings(
    switches: KnowledgeSettingsDep, admin: TenantAdminDep
) -> KnowledgeSettingsRead:
    """The workspace's retrieval switches, and what is in effect after the defaults."""
    return KnowledgeSettingsRead(**await switches.view())


@router.patch("/settings", response_model=KnowledgeSettingsRead)
async def update_knowledge_settings(
    body: KnowledgeSettingsUpdate,
    switches: KnowledgeSettingsDep,
    admin: TenantAdminDep,
) -> KnowledgeSettingsRead:
    """Override a retrieval switch for this workspace; null returns it to the default.

    Audited: these decide whether answers are re-ranked, whether a price the
    agent quotes is checked, and whether a search runs before the first round.
    """
    view = await switches.update(body.model_dump(exclude_unset=True), actor=admin.user)
    return KnowledgeSettingsRead(**view)


@router.get("/bases", response_model=list[KnowledgeBaseRead])
async def list_knowledge_bases(
    knowledge: KnowledgeServiceDep,
    workspace: ActiveWorkspaceDep,
    response: Response,
    limit: LimitQuery = 50,
    cursor: CursorQuery = None,
) -> list[KnowledgeBaseRead]:
    """The knowledge bases this workspace owns, newest first.

    The next page's cursor, when there is one, is in `X-Next-Cursor`.
    """
    bases, next_cursor = await knowledge.list_knowledge_bases_page(limit=limit, cursor=cursor)
    if next_cursor is not None:
        response.headers[NEXT_CURSOR_HEADER] = next_cursor
    return [KnowledgeBaseRead.from_model(base) for base in bases]


@router.post(
    "/bases",
    response_model=KnowledgeBaseRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_knowledge_base(
    payload: KnowledgeBaseCreateRequest,
    knowledge: KnowledgeServiceDep,
    admin: TenantAdminDep,
) -> KnowledgeBaseRead:
    """Create a knowledge base. Names are unique within a workspace."""
    base = await knowledge.create_knowledge_base(
        name=payload.name,
        description=payload.description,
        actor=admin.user,
    )
    return KnowledgeBaseRead.from_model(base)


@router.get("/bases/{knowledge_base_id}", response_model=KnowledgeBaseRead)
async def get_knowledge_base(
    knowledge_base_id: uuid.UUID,
    knowledge: KnowledgeServiceDep,
    workspace: ActiveWorkspaceDep,
) -> KnowledgeBaseRead:
    base = await knowledge.get_knowledge_base(knowledge_base_id)
    return KnowledgeBaseRead.from_model(base)


@router.get(
    "/bases/{knowledge_base_id}/documents",
    response_model=list[DocumentRead],
)
async def list_documents(
    knowledge_base_id: uuid.UUID,
    knowledge: KnowledgeServiceDep,
    workspace: ActiveWorkspaceDep,
    response: Response,
    limit: LimitQuery = 50,
    cursor: CursorQuery = None,
    title: Annotated[str | None, Query(max_length=300)] = None,
    status_filter: Annotated[DocumentStatus | None, Query(alias="status")] = None,
    source: DocumentSource | None = None,
) -> list[DocumentRead]:
    """Documents in this knowledge base, most recently added first.

    Every document is reachable: the next page's cursor is in `X-Next-Cursor`
    (RV-13). `title` matches anywhere in the title, case-insensitively.
    """
    documents, next_cursor = await knowledge.list_documents_page(
        knowledge_base_id=knowledge_base_id,
        limit=limit,
        cursor=cursor,
        title=title,
        status=status_filter,
        source=source,
    )
    if next_cursor is not None:
        response.headers[NEXT_CURSOR_HEADER] = next_cursor
    return [DocumentRead.from_view(document) for document in documents]


@router.patch("/bases/{knowledge_base_id}", response_model=KnowledgeBaseRead)
async def update_knowledge_base(
    knowledge_base_id: uuid.UUID,
    payload: KnowledgeBaseUpdateRequest,
    knowledge: KnowledgeServiceDep,
    admin: TenantAdminDep,
) -> KnowledgeBaseRead:
    """Rename a knowledge base or change its description."""
    base = await knowledge.update_knowledge_base(
        knowledge_base_id, name=payload.name, description=payload.description, actor=admin.user
    )
    return KnowledgeBaseRead.from_model(base)


@router.delete(
    "/bases/{knowledge_base_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_model=None,
)
async def delete_knowledge_base(
    knowledge_base_id: uuid.UUID,
    knowledge: KnowledgeServiceDep,
    admin: TenantAdminDep,
    cascade: bool = False,
) -> None:
    """Delete a knowledge base. One that holds documents needs `cascade=true`.

    Refused with `knowledge_base_not_empty` otherwise: deleting it deletes what
    the agents answer from, and that should be said rather than discovered.
    """
    await knowledge.delete_knowledge_base(knowledge_base_id, cascade=cascade, actor=admin.user)


@router.get("/documents", response_model=CursorPage[DocumentRead])
async def list_all_documents(
    knowledge: KnowledgeServiceDep,
    workspace: ActiveWorkspaceDep,
    limit: LimitQuery = 50,
    cursor: CursorQuery = None,
    knowledge_base_id: uuid.UUID | None = None,
    title: Annotated[str | None, Query(max_length=300)] = None,
    status_filter: Annotated[DocumentStatus | None, Query(alias="status")] = None,
    source: DocumentSource | None = None,
) -> CursorPage[DocumentRead]:
    """Every document of the workspace, across knowledge bases, newest first (FX-2.4)."""
    documents, next_cursor = await knowledge.list_documents_page(
        knowledge_base_id=knowledge_base_id,
        limit=limit,
        cursor=cursor,
        title=title,
        status=status_filter,
        source=source,
    )
    return CursorPage[DocumentRead](
        items=[DocumentRead.from_view(document) for document in documents],
        next_cursor=next_cursor,
    )


@router.post(
    "/bases/{knowledge_base_id}/documents",
    response_model=DocumentSubmission,
    status_code=status.HTTP_202_ACCEPTED,
)
async def submit_document(
    knowledge_base_id: uuid.UUID,
    payload: DocumentCreateRequest,
    knowledge: KnowledgeServiceDep,
    admin: TenantAdminDep,
    entitlements: EntitlementServiceDep,
    replace: bool = False,
) -> DocumentSubmission:
    """Record a document for ingestion.

    Answers `202`, not `201`: the document exists but is not yet retrievable.
    Poll the document until its status is `ready`. Submitting identical text
    twice returns the existing document with `created` false rather than
    duplicating it, and applies a changed title, filename or media type
    (`metadata_updated`).

    A document whose source key - `source_key`, or the filename - already
    exists is refused with `409 document_source_exists` naming it; with
    `replace=true` its content is replaced instead (RQ-07). Text another
    knowledge base of the workspace already holds is refused with `409
    document_exists_in_other_knowledge_base` (RQ-08).

    The text is extracted before the plan's document limit is consulted, and
    the limit's lock is taken only when a new document is created (RV-10): a
    repeat or a replacement never needs a free slot.
    """

    async def reserve_slot() -> object:
        return await entitlements.reserve_or_refuse(LimitKey.KNOWLEDGE_DOCUMENTS)

    document, created = await knowledge.submit(
        knowledge_base_id=knowledge_base_id,
        title=payload.title,
        raw=payload.content,
        source=payload.source,
        filename=payload.filename,
        media_type=payload.media_type,
        actor=admin.user,
        source_key=payload.source_key,
        replace=replace,
        valid_from=payload.valid_from,
        valid_until=payload.valid_until,
        supersedes_document_id=payload.supersedes_document_id,
        reserve_slot=reserve_slot,
        release_for_extraction=True,
    )
    return DocumentSubmission(document=DocumentRead.from_view(document), created=created)


@router.put(
    "/documents/{document_id}/content",
    response_model=DocumentSubmission,
    status_code=status.HTTP_202_ACCEPTED,
)
async def replace_document_content(
    document_id: uuid.UUID,
    payload: DocumentReplaceRequest,
    knowledge: KnowledgeServiceDep,
    admin: TenantAdminDep,
) -> DocumentSubmission:
    """Replace a document's content with a new version (RQ-06, RV-02).

    The current version keeps serving until the new one is indexed, then the
    two swap in one transaction: never both served, never neither. A failed
    replacement leaves the current version serving and shows the failure on the
    document. The same text as now changes only the title, filename or media
    type (`outcome: metadata_only`). Text another document of the workspace
    holds is refused with `409 document_content_exists`. No plan slot is used.
    """
    document, outcome = await knowledge.replace_content(
        document_id,
        raw=payload.content,
        source=payload.source,
        title=payload.title,
        filename=payload.filename,
        media_type=payload.media_type,
        actor=admin.user,
        release_for_extraction=True,
    )
    return DocumentSubmission(
        document=DocumentRead.from_view(document), created=False, outcome=outcome
    )


async def _read_upload(file: UploadFile) -> bytes:
    """The uploaded file, refused with `413` as soon as it passes the largest limit."""
    chunks: list[bytes] = []
    total = 0
    while chunk := await file.read(UPLOAD_CHUNK_BYTES):
        total += len(chunk)
        if total > document_formats.MAX_TEXT_UPLOAD_BYTES:
            raise document_formats.UploadTooLargeError()
        chunks.append(chunk)
    return b"".join(chunks)


@router.post(
    "/bases/{knowledge_base_id}/documents/upload",
    response_model=DocumentSubmission,
    status_code=status.HTTP_202_ACCEPTED,
)
async def upload_document(
    knowledge_base_id: uuid.UUID,
    file: Annotated[UploadFile, File()],
    title: Annotated[StorableText, Form(min_length=1, max_length=MAX_DOCUMENT_TITLE_LENGTH)],
    knowledge: KnowledgeServiceDep,
    admin: TenantAdminDep,
    entitlements: EntitlementServiceDep,
    source: Annotated[DocumentSource | None, Form()] = None,
    source_key: Annotated[StorableText | None, Form(min_length=1, max_length=300)] = None,
    valid_from: Annotated[datetime | None, Form()] = None,
    valid_until: Annotated[datetime | None, Form()] = None,
    supersedes_document_id: Annotated[uuid.UUID | None, Form()] = None,
    replace: bool = False,
) -> DocumentSubmission:
    """`POST /bases/{id}/documents` as a multipart file (RQ-22).

    The same pipeline, limits and answers as the JSON route; only the transport
    differs - no base64, so a file is not inflated by a third. `source` is
    taken from the form, else from the file's extension (`.csv`, `.xlsx`,
    `.docx`, `.html`, `.pdf`, `.md`), else text. A file larger than any
    document may be is refused with `413 document_too_large`; one whose bytes
    are not the declared format with `422 document_format_mismatch`; one past
    a row, column, cell, archive or time limit with `422
    document_limit_exceeded` - never truncated.
    """
    chosen = document_formats.upload_source(source, file.filename)
    raw = document_formats.upload_as_submission(await _read_upload(file), source=chosen)

    async def reserve_slot() -> object:
        return await entitlements.reserve_or_refuse(LimitKey.KNOWLEDGE_DOCUMENTS)

    document, created = await knowledge.submit(
        knowledge_base_id=knowledge_base_id,
        title=title,
        raw=raw,
        source=chosen,
        filename=file.filename,
        media_type=document_formats.MEDIA_TYPES[chosen],
        actor=admin.user,
        source_key=source_key,
        replace=replace,
        valid_from=valid_from,
        valid_until=valid_until,
        supersedes_document_id=supersedes_document_id,
        reserve_slot=reserve_slot,
        release_for_extraction=True,
    )
    return DocumentSubmission(document=DocumentRead.from_view(document), created=created)


@router.put(
    "/documents/{document_id}/content/upload",
    response_model=DocumentSubmission,
    status_code=status.HTTP_202_ACCEPTED,
)
async def upload_document_content(
    document_id: uuid.UUID,
    file: Annotated[UploadFile, File()],
    knowledge: KnowledgeServiceDep,
    admin: TenantAdminDep,
    source: Annotated[DocumentSource | None, Form()] = None,
    title: Annotated[
        StorableText | None, Form(min_length=1, max_length=MAX_DOCUMENT_TITLE_LENGTH)
    ] = None,
) -> DocumentSubmission:
    """`PUT /documents/{id}/content` as a multipart file (RQ-22): replaces, never duplicates."""
    chosen = document_formats.upload_source(source, file.filename)
    raw = document_formats.upload_as_submission(await _read_upload(file), source=chosen)
    document, outcome = await knowledge.replace_content(
        document_id,
        raw=raw,
        source=chosen,
        title=title,
        filename=file.filename,
        media_type=document_formats.MEDIA_TYPES[chosen],
        actor=admin.user,
        release_for_extraction=True,
    )
    return DocumentSubmission(
        document=DocumentRead.from_view(document), created=False, outcome=outcome
    )


@router.get("/documents/{document_id}/similar", response_model=list[DocumentRead])
async def similar_documents(
    document_id: uuid.UUID,
    knowledge: KnowledgeServiceDep,
    workspace: ActiveWorkspaceDep,
) -> list[DocumentRead]:
    """Documents that look like other versions of this one - same source key,
    title or filename - for offering "Replace existing?" (FX-2.4)."""
    return [DocumentRead.from_view(view) for view in await knowledge.similar_documents(document_id)]


@router.get("/documents/{document_id}", response_model=DocumentRead)
async def get_document(
    document_id: uuid.UUID,
    knowledge: KnowledgeServiceDep,
    workspace: ActiveWorkspaceDep,
) -> DocumentRead:
    """One document: whether it serves, and what its latest indexing attempt is doing."""
    document = await knowledge.get_document(document_id)
    return DocumentRead.from_view(document)


@router.post(
    "/documents/{document_id}/ingest",
    response_model=DocumentRead,
    status_code=status.HTTP_202_ACCEPTED,
)
async def reingest_document(
    document_id: uuid.UUID,
    knowledge: KnowledgeServiceDep,
    admin: TenantAdminDep,
) -> DocumentRead:
    """Queue a document to be indexed again.

    How a failed document is retried once its cause is fixed. Safe on a document
    that is ready: it keeps serving its current version until the new one is
    complete, and a failed re-index leaves that version serving. Coalesced - a
    request made while an attempt is already outstanding asks for nothing more.
    """
    document = await knowledge.reindex(document_id, actor=admin.user)
    return DocumentRead.from_view(document)


@router.delete(
    "/documents/{document_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    # See the note on the logout route: a 204 must declare no model.
    response_model=None,
)
async def delete_document(
    document_id: uuid.UUID,
    knowledge: KnowledgeServiceDep,
    admin: TenantAdminDep,
) -> None:
    """Remove a document and every chunk derived from it.

    A hard delete. A workspace removing a document is usually removing something
    that should no longer be said to customers, and a soft-deleted row that
    retrieval forgot to filter would keep saying it.
    """
    await knowledge.delete_document(document_id, actor=admin.user)
