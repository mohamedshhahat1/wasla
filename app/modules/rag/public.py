"""What `rag` offers the other modules. Everything else here is its own business.

Tables another module may name in a read query, and never write:
- `Document`
- `DocumentIndexGeneration`
"""

from __future__ import annotations

from app.modules.rag.access import (
    clear_chunks,
    count_documents,
    create_document,
    create_generation,
    document_page,
    documents_in,
    find_document_by_hash,
    find_document_by_hash_in_workspace,
    find_document_by_source_key,
    gap_topics,
    generation_in_flight,
    latest_generation,
    lock_document,
    next_generation_number,
    original_file_keys,
    query_space,
    require_document,
    similar_documents,
)
from app.modules.rag.embeddings.embedding_spaces import next_space_client
from app.modules.rag.embeddings.query_embedding_cache import QueryEmbeddingCache
from app.modules.rag.ingestion.document_formats import (
    BINARY_SOURCES,
    MAX_TEXT_UPLOAD_BYTES,
    UploadTooLargeError,
    extract_bounded,
    extract_csv,
    max_upload_bytes,
    upload_as_submission,
    upload_extensions,
    upload_source,
)
from app.modules.rag.ingestion.document_formats import MEDIA_TYPES as DOCUMENT_MEDIA_TYPES
from app.modules.rag.ingestion.document_formats import refusal_code as document_refusal_code
from app.modules.rag.ingestion.document_indexing import (
    ClaimRefusal,
    IndexingRun,
    run_indexing,
    session_units,
)
from app.modules.rag.ingestion.generation_terms import (
    TRIGGER_REINDEX,
    TRIGGER_REPLACED,
    TRIGGER_RESUBMITTED,
    TRIGGER_SHADOW,
    TRIGGER_SUBMITTED,
    Snapshot,
)
from app.modules.rag.ingestion.identity import content_hash as document_content_hash
from app.modules.rag.ingestion.identity import derive_source_key
from app.modules.rag.ingestion.pdf_structure import structure as pdf_structure
from app.modules.rag.ingestion.pdf_structure import warnings_for as extraction_warnings_for
from app.modules.rag.ingestion.queue import IngestionJob, IngestionQueue
from app.modules.rag.models import (
    EMBEDDING_DIMENSIONS,
    Document,
    DocumentIndexGeneration,
    DocumentSource,
    DocumentStatus,
    GenerationState,
)
from app.modules.rag.retrieval.policy import (
    KNOWLEDGE_SCOPE_KEY,
    WORKSPACE_SWITCHES,
    KnowledgeSwitches,
    RetrievalPolicy,
    knowledge_scope,
)
from app.modules.rag.retrieval.policy import resolve as resolve_policy
from app.modules.rag.retrieval.ranking import PARTIAL as MATCH_PARTIAL
from app.modules.rag.retrieval.ranking import STRONG as MATCH_STRONG
from app.modules.rag.retrieval.rerank import LlmReranker
from app.modules.rag.retrieval.retrieval_service import (
    DEFAULT_TOP_K,
    MAX_QUERY_CHARACTERS,
    MAX_TOP_K,
    Retrieval,
    RetrievalService,
    effective_top_k,
)
from app.modules.rag.text_normalisation import for_matching as text_for_matching
from app.modules.rag.text_normalisation import for_storage as text_for_storage

__all__ = [
    "BINARY_SOURCES",
    "DEFAULT_TOP_K",
    "DOCUMENT_MEDIA_TYPES",
    "EMBEDDING_DIMENSIONS",
    "KNOWLEDGE_SCOPE_KEY",
    "MATCH_PARTIAL",
    "MATCH_STRONG",
    "MAX_QUERY_CHARACTERS",
    "MAX_TEXT_UPLOAD_BYTES",
    "MAX_TOP_K",
    "TRIGGER_REINDEX",
    "TRIGGER_REPLACED",
    "TRIGGER_RESUBMITTED",
    "TRIGGER_SHADOW",
    "TRIGGER_SUBMITTED",
    "WORKSPACE_SWITCHES",
    "ClaimRefusal",
    "Document",
    "DocumentIndexGeneration",
    "DocumentSource",
    "DocumentStatus",
    "GenerationState",
    "IndexingRun",
    "IngestionJob",
    "IngestionQueue",
    "KnowledgeSwitches",
    "LlmReranker",
    "QueryEmbeddingCache",
    "Retrieval",
    "RetrievalPolicy",
    "RetrievalService",
    "Snapshot",
    "UploadTooLargeError",
    "clear_chunks",
    "count_documents",
    "create_document",
    "create_generation",
    "derive_source_key",
    "document_content_hash",
    "document_page",
    "document_refusal_code",
    "documents_in",
    "effective_top_k",
    "extract_bounded",
    "extract_csv",
    "extraction_warnings_for",
    "find_document_by_hash",
    "find_document_by_hash_in_workspace",
    "find_document_by_source_key",
    "gap_topics",
    "generation_in_flight",
    "knowledge_scope",
    "latest_generation",
    "lock_document",
    "max_upload_bytes",
    "next_generation_number",
    "next_space_client",
    "original_file_keys",
    "pdf_structure",
    "query_space",
    "require_document",
    "resolve_policy",
    "run_indexing",
    "session_units",
    "similar_documents",
    "text_for_matching",
    "text_for_storage",
    "upload_as_submission",
    "upload_extensions",
    "upload_source",
]
