"""Hospital knowledge documents and pgvector-enabled chunks."""

from datetime import datetime
import uuid

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

KNOWLEDGE_CATEGORIES = (
    "POLICY",
    "FAQ",
    "PREPARATION",
    "BILLING",
    "VISITING_HOURS",
    "EMERGENCY_PROTOCOL",
)
KNOWLEDGE_APPROVAL_STATUSES = ("DRAFT", "APPROVED", "ARCHIVED", "REJECTED")
EMBEDDING_DIMENSIONS = 1536


class KnowledgeDocument(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Hospital-owned knowledge document with versioning and approval tracking."""

    __tablename__ = "knowledge_documents"
    __table_args__ = (
        ForeignKeyConstraint(
            ["hospital_id", "department_id"],
            ["departments.hospital_id", "departments.id"],
            name="fk_knowledge_documents_hospital_department",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["hospital_id", "approved_by_staff_id"],
            ["staff_profiles.hospital_id", "staff_profiles.id"],
            name="fk_knowledge_documents_hospital_staff",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "hospital_id",
            "doc_code",
            "version",
            name="uq_knowledge_documents_hospital_code_version",
        ),
        UniqueConstraint("hospital_id", "id", name="uq_knowledge_documents_hospital_id_id"),
        CheckConstraint(f"category IN {KNOWLEDGE_CATEGORIES}", name="category_valid"),
        CheckConstraint(
            f"approval_status IN {KNOWLEDGE_APPROVAL_STATUSES}",
            name="approval_status_valid",
        ),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint(
            "(approval_status <> 'APPROVED') OR (approved_at IS NOT NULL)",
            name="approved_at_required_when_approved",
        ),
        Index(
            "ix_knowledge_documents_hospital_approved",
            "hospital_id",
            "approval_status",
            "is_active",
        ),
    )

    hospital_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("hospitals.id", ondelete="RESTRICT"),
        nullable=False,
    )
    department_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    doc_code: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    category: Mapped[str] = mapped_column(String(48), nullable=False)
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    source_reference: Mapped[str] = mapped_column(String(255), nullable=False)
    approval_status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="DRAFT", server_default=text("'DRAFT'")
    )
    approved_by_staff_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True
    )
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    checksum_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )

    chunks: Mapped[list["KnowledgeChunk"]] = relationship(
        back_populates="document",
        cascade="all, delete-orphan",
    )


class KnowledgeChunk(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Chunked document segment supporting 1536-dim pgvector embeddings."""

    __tablename__ = "knowledge_chunks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["hospital_id", "document_id"],
            ["knowledge_documents.hospital_id", "knowledge_documents.id"],
            name="fk_knowledge_chunks_hospital_document",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "hospital_id",
            "document_id",
            "chunk_index",
            name="uq_knowledge_chunks_hospital_doc_index",
        ),
        CheckConstraint("chunk_index >= 0", name="chunk_index_nonnegative"),
        CheckConstraint(
            "(token_count IS NULL) OR (token_count >= 0)",
            name="token_count_nonnegative",
        ),
        Index(
            "ix_knowledge_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_with={"m": 16, "ef_construction": 64},
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    hospital_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("hospitals.id", ondelete="RESTRICT"),
        nullable=False,
    )
    document_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    chunk_text: Mapped[str] = mapped_column(Text, nullable=False)
    token_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    embedding: Mapped[list[float] | None] = mapped_column(
        Vector(EMBEDDING_DIMENSIONS), nullable=True
    )
    embedding_model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    metadata_json: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )

    document: Mapped["KnowledgeDocument"] = relationship(back_populates="chunks")
