"""Pydantic schemas for hospital knowledge documents, RAG answers, and sources."""

from __future__ import annotations

from datetime import datetime
import uuid

from pydantic import BaseModel, Field


class KnowledgeSourceRef(BaseModel):
    """Grounded citation for a retrieved approved hospital knowledge chunk."""

    document_id: uuid.UUID
    chunk_id: uuid.UUID
    doc_code: str
    title: str
    category: str
    version: int
    source_reference: str
    similarity: float = Field(ge=0.0, le=1.0)
    excerpt: str


class KnowledgeDocumentSummary(BaseModel):
    """Hospital-scoped knowledge document metadata."""

    id: uuid.UUID
    hospital_id: uuid.UUID
    department_id: uuid.UUID | None = None
    doc_code: str
    title: str
    category: str
    version: int
    source_reference: str
    approval_status: str
    approved_at: datetime | None = None
    is_active: bool
    chunk_count: int = 0
    embedded_chunk_count: int = 0


class KnowledgeDocumentListResponse(BaseModel):
    items: list[KnowledgeDocumentSummary]
    total: int


class EmbeddingSyncRequest(BaseModel):
    force: bool = False


class EmbeddingSyncResponse(BaseModel):
    hospital_id: uuid.UUID
    embedding_model: str
    total_approved_chunks: int
    newly_embedded_chunks: int
    skipped_up_to_date_chunks: int
    latency_ms: float


class KnowledgeQueryRequest(BaseModel):
    question: str = Field(min_length=2, max_length=1000)
    language: str = Field(default="en", min_length=2, max_length=16)
    top_k: int | None = Field(default=None, ge=1, le=10)
    similarity_threshold: float | None = Field(default=None, ge=0.0, le=1.0)


class KnowledgeQueryResponse(BaseModel):
    hospital_id: uuid.UUID
    question: str
    language: str
    grounded: bool
    answer: str
    sources: list[KnowledgeSourceRef] = Field(default_factory=list)
    injection_filtered: bool = False
    offer_human_handoff: bool = False
    embedding_latency_ms: float = 0.0
    retrieval_latency_ms: float = 0.0
    generation_latency_ms: float = 0.0
