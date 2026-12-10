"""Protected AI conversation APIs and bounded OpenAI readiness verification."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Header, status
from sqlalchemy.orm import Session, sessionmaker

from app.ai.openai_client import OpenAIIntentClient
from app.core.auth import AuthContext, get_current_auth_context
from app.core.config import Settings, get_settings
from app.core.fault_injection import active_fault_scope, parse_fault_header
from app.db.session import get_db_session_factory
from app.schemas.conversation import (
    ConversationMessageRequest,
    ConversationResponse,
    ConversationStartRequest,
    ConversationStatusResponse,
)
from app.services.conversation_service import ConversationService

router = APIRouter(prefix="/api/v1", tags=["AI Receptionist Conversations"])
_service = ConversationService()


@router.post(
    "/conversations",
    response_model=ConversationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Start a persistent AI receptionist conversation",
)
async def start_conversation(
    payload: ConversationStartRequest | None = None,
    fault_header: str | None = Header(default=None, alias="X-CareLoop-Fault"),
    auth: AuthContext = Depends(get_current_auth_context),
    settings: Settings = Depends(get_settings),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> ConversationResponse:
    faults = parse_fault_header(fault_header, auth=auth, settings=settings)
    effective = payload or ConversationStartRequest()
    with active_fault_scope(faults):
        return await _service.start_conversation(
            session_factory, auth=auth, payload=effective
        )


@router.post(
    "/conversations/{conversation_id}/messages",
    response_model=ConversationResponse,
    status_code=status.HTTP_200_OK,
    summary="Process a patient turn through safety gateway, GPT-5 Nano, and typed tools",
)
async def send_conversation_message(
    conversation_id: uuid.UUID,
    payload: ConversationMessageRequest,
    fault_header: str | None = Header(default=None, alias="X-CareLoop-Fault"),
    auth: AuthContext = Depends(get_current_auth_context),
    settings: Settings = Depends(get_settings),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> ConversationResponse:
    faults = parse_fault_header(fault_header, auth=auth, settings=settings)
    with active_fault_scope(faults):
        return await _service.process_message(
            session_factory,
            auth=auth,
            conversation_id=conversation_id,
            payload=payload,
        )


@router.get(
    "/conversations/{conversation_id}",
    response_model=ConversationResponse,
    status_code=status.HTTP_200_OK,
    summary="Retrieve full persistent conversation state",
)
def get_conversation(
    conversation_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_auth_context),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> ConversationResponse:
    return _service.get_conversation(
        session_factory, auth=auth, conversation_id=conversation_id
    )


@router.get(
    "/conversations/{conversation_id}/status",
    response_model=ConversationStatusResponse,
    status_code=status.HTTP_200_OK,
    summary="Retrieve concise journey, confirmation, recovery, and handoff status",
)
def get_conversation_status(
    conversation_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_auth_context),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> ConversationStatusResponse:
    return _service.get_conversation_status(
        session_factory, auth=auth, conversation_id=conversation_id
    )


@router.post(
    "/ai/verify",
    status_code=status.HTTP_200_OK,
    summary="Run a bounded live OpenAI verification probe and cache timestamped readiness",
)
async def verify_openai_readiness(
    auth: AuthContext = Depends(get_current_auth_context),
    settings: Settings = Depends(get_settings),
) -> dict[str, object]:
    auth.require_permission("recovery:read")
    client = OpenAIIntentClient(settings)
    record = await client.verify_integration()
    return {
        "verified": record.verified,
        "status": record.status,
        "model": record.model,
        "verified_at": record.verified_at.isoformat() if record.verified_at else None,
        "latency_ms": record.latency_ms,
        "ttl_seconds": settings.openai_readiness_ttl_seconds,
        "note": record.note,
    }
