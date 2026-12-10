"""Protected hospital knowledge document listing, embedding sync, and RAG query APIs."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session, sessionmaker

from app.ai.rag_service import RAGService
from app.core.auth import AuthContext, get_current_auth_context
from app.db.session import get_db_session_factory
from app.schemas.knowledge import (
    EmbeddingSyncRequest,
    EmbeddingSyncResponse,
    KnowledgeDocumentListResponse,
    KnowledgeQueryRequest,
    KnowledgeQueryResponse,
)

router = APIRouter(prefix="/api/v1/knowledge", tags=["Hospital Knowledge RAG"])
_rag_service = RAGService()


@router.get(
    "/documents",
    response_model=KnowledgeDocumentListResponse,
    status_code=status.HTTP_200_OK,
    summary="List hospital-scoped knowledge documents and embedding status",
)
def list_knowledge_documents(
    approved_only: bool = Query(default=False),
    auth: AuthContext = Depends(get_current_auth_context),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> KnowledgeDocumentListResponse:
    return _rag_service.list_documents(
        session_factory, auth=auth, approved_only=approved_only
    )


@router.post(
    "/embeddings/sync",
    response_model=EmbeddingSyncResponse,
    status_code=status.HTTP_200_OK,
    summary="Idempotently generate pgvector embeddings for approved hospital knowledge chunks (staff only)",
)
async def sync_knowledge_embeddings(
    payload: EmbeddingSyncRequest | None = None,
    auth: AuthContext = Depends(get_current_auth_context),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> EmbeddingSyncResponse:
    auth.require_permission("recovery:retry")
    req = payload or EmbeddingSyncRequest()
    return await _rag_service.sync_approved_embeddings(
        session_factory,
        hospital_id=auth.hospital_id,
        actor_type=auth.actor_type,
        actor_id=auth.actor_id,
        force=req.force,
    )


@router.post(
    "/query",
    response_model=KnowledgeQueryResponse,
    status_code=status.HTTP_200_OK,
    summary="Query approved hospital knowledge via pgvector similarity and grounded GPT-5 Nano",
)
async def query_hospital_knowledge(
    payload: KnowledgeQueryRequest,
    auth: AuthContext = Depends(get_current_auth_context),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> KnowledgeQueryResponse:
    return await _rag_service.answer_hospital_query(
        session_factory,
        hospital_id=auth.hospital_id,
        question=payload.question,
        language=payload.language,
        top_k=payload.top_k,
        similarity_threshold=payload.similarity_threshold,
    )
