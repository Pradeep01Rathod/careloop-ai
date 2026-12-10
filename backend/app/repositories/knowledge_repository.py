"""PostgreSQL + pgvector repository for hospital-scoped knowledge retrieval."""

from __future__ import annotations

from dataclasses import dataclass
import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import KnowledgeChunk, KnowledgeDocument


@dataclass(frozen=True)
class RetrievedChunkRow:
    """Raw pgvector similarity match joined with its approved KnowledgeDocument."""

    chunk_id: uuid.UUID
    document_id: uuid.UUID
    doc_code: str
    title: str
    category: str
    version: int
    source_reference: str
    chunk_text: str
    similarity: float


class KnowledgeRepository:
    """Strict tenant-isolated and approval-filtered knowledge queries."""

    def list_documents_with_counts(
        self,
        session: Session,
        *,
        hospital_id: uuid.UUID,
        approved_only: bool = False,
    ) -> list[tuple[KnowledgeDocument, int, int]]:
        stmt = (
            select(
                KnowledgeDocument,
                func.count(KnowledgeChunk.id).label("chunk_count"),
                func.count(KnowledgeChunk.embedding).label("embedded_count"),
            )
            .outerjoin(
                KnowledgeChunk,
                (KnowledgeChunk.document_id == KnowledgeDocument.id)
                & (KnowledgeChunk.hospital_id == KnowledgeDocument.hospital_id),
            )
            .where(KnowledgeDocument.hospital_id == hospital_id)
            .group_by(KnowledgeDocument.id)
            .order_by(KnowledgeDocument.doc_code.asc(), KnowledgeDocument.version.desc())
        )
        if approved_only:
            stmt = stmt.where(
                KnowledgeDocument.approval_status == "APPROVED",
                KnowledgeDocument.is_active.is_(True),
            )
        rows = session.execute(stmt).all()
        return [(row[0], int(row[1]), int(row[2])) for row in rows]

    def list_approved_chunks_for_embedding(
        self,
        session: Session,
        *,
        hospital_id: uuid.UUID,
    ) -> list[tuple[KnowledgeChunk, KnowledgeDocument]]:
        stmt = (
            select(KnowledgeChunk, KnowledgeDocument)
            .join(
                KnowledgeDocument,
                (KnowledgeChunk.document_id == KnowledgeDocument.id)
                & (KnowledgeChunk.hospital_id == KnowledgeDocument.hospital_id),
            )
            .where(
                KnowledgeDocument.hospital_id == hospital_id,
                KnowledgeDocument.approval_status == "APPROVED",
                KnowledgeDocument.is_active.is_(True),
            )
            .order_by(KnowledgeDocument.doc_code.asc(), KnowledgeChunk.chunk_index.asc())
        )
        return list(session.execute(stmt).all())

    def search_approved_chunks(
        self,
        session: Session,
        *,
        hospital_id: uuid.UUID,
        query_embedding: list[float],
        top_k: int = 3,
        similarity_threshold: float = 0.35,
    ) -> list[RetrievedChunkRow]:
        """Search pgvector cosine similarity strictly within approved, active hospital docs."""
        distance_expr = KnowledgeChunk.embedding.cosine_distance(query_embedding)
        similarity_expr = (1.0 - distance_expr).label("similarity")

        stmt = (
            select(
                KnowledgeChunk.id,
                KnowledgeDocument.id,
                KnowledgeDocument.doc_code,
                KnowledgeDocument.title,
                KnowledgeDocument.category,
                KnowledgeDocument.version,
                KnowledgeDocument.source_reference,
                KnowledgeChunk.chunk_text,
                similarity_expr,
            )
            .join(
                KnowledgeDocument,
                (KnowledgeChunk.document_id == KnowledgeDocument.id)
                & (KnowledgeChunk.hospital_id == KnowledgeDocument.hospital_id),
            )
            .where(
                KnowledgeChunk.hospital_id == hospital_id,
                KnowledgeDocument.hospital_id == hospital_id,
                KnowledgeDocument.approval_status == "APPROVED",
                KnowledgeDocument.is_active.is_(True),
                KnowledgeChunk.embedding.is_not(None),
                (1.0 - distance_expr) >= similarity_threshold,
            )
            .order_by(distance_expr.asc())
            .limit(top_k)
        )
        rows = session.execute(stmt).all()
        return [
            RetrievedChunkRow(
                chunk_id=r[0],
                document_id=r[1],
                doc_code=r[2],
                title=r[3],
                category=r[4],
                version=r[5],
                source_reference=r[6],
                chunk_text=r[7],
                similarity=max(0.0, min(1.0, round(float(r[8]), 4))),
            )
            for r in rows
        ]
