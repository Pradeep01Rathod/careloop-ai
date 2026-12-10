"""Protected staff APIs for accountable human handoff queues, ownership, and SLA escalation."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session, sessionmaker

from app.core.auth import AuthContext, get_current_auth_context
from app.db.session import get_db_session_factory
from app.schemas.handoff import (
    HandoffAcknowledgeRequest,
    HandoffAssignRequest,
    HandoffOverdueEscalationResponse,
    HandoffResolveRequest,
    HandoffStaffListResponse,
    HandoffTaskDetail,
    HandoffTaskListResponse,
)
from app.services.handoff_service import HandoffService

router = APIRouter(prefix="/api/v1/handoffs", tags=["Accountable Human Handoffs"])
_handoff_service = HandoffService()


@router.get(
    "",
    response_model=HandoffTaskListResponse,
    status_code=status.HTTP_200_OK,
    summary="List and filter hospital handoff tasks (staff only)",
)
def list_handoff_tasks(
    resolution_status: str | None = Query(default=None),
    priority: str | None = Query(default=None),
    queue_name: str | None = Query(default=None),
    assigned_staff_id: uuid.UUID | None = Query(default=None),
    overdue_only: bool = Query(default=False),
    limit: int = Query(default=100, ge=1, le=200),
    auth: AuthContext = Depends(get_current_auth_context),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> HandoffTaskListResponse:
    return _handoff_service.list_handoffs(
        session_factory,
        auth=auth,
        resolution_status=resolution_status,
        priority=priority,
        queue_name=queue_name,
        assigned_staff_id=assigned_staff_id,
        overdue_only=overdue_only,
        limit=limit,
    )


@router.get(
    "/overdue",
    response_model=HandoffTaskListResponse,
    status_code=status.HTTP_200_OK,
    summary="List overdue unacknowledged handoff tasks (staff only)",
)
def list_overdue_handoff_tasks(
    limit: int = Query(default=100, ge=1, le=200),
    auth: AuthContext = Depends(get_current_auth_context),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> HandoffTaskListResponse:
    return _handoff_service.list_handoffs(
        session_factory, auth=auth, overdue_only=True, limit=limit
    )


@router.get(
    "/staff",
    response_model=HandoffStaffListResponse,
    status_code=status.HTTP_200_OK,
    summary="List eligible on-duty staff members in the authenticated hospital",
)
def list_eligible_staff(
    auth: AuthContext = Depends(get_current_auth_context),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> HandoffStaffListResponse:
    return _handoff_service.list_eligible_staff(session_factory, auth=auth)


@router.post(
    "/escalate-overdue",
    response_model=HandoffOverdueEscalationResponse,
    status_code=status.HTTP_200_OK,
    summary="Escalate overdue unacknowledged handoffs to an eligible supervisor",
)
def escalate_overdue_handoffs(
    auth: AuthContext = Depends(get_current_auth_context),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> HandoffOverdueEscalationResponse:
    auth.require_permission("handoff:escalate")
    return _handoff_service.escalate_overdue_handoffs(
        session_factory,
        hospital_id=auth.hospital_id,
        actor_type=auth.actor_type,
        actor_id=auth.actor_id,
    )


@router.get(
    "/{handoff_id}",
    response_model=HandoffTaskDetail,
    status_code=status.HTTP_200_OK,
    summary="View handoff task details and lifecycle audit history (staff only)",
)
def get_handoff_task(
    handoff_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_auth_context),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> HandoffTaskDetail:
    return _handoff_service.get_handoff(
        session_factory, auth=auth, handoff_id=handoff_id
    )


@router.post(
    "/{handoff_id}/assign",
    response_model=HandoffTaskDetail,
    status_code=status.HTTP_200_OK,
    summary="Assign or reassign a handoff task to an eligible on-duty staff member",
)
def assign_handoff_task(
    handoff_id: uuid.UUID,
    payload: HandoffAssignRequest,
    auth: AuthContext = Depends(get_current_auth_context),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> HandoffTaskDetail:
    return _handoff_service.assign_handoff(
        session_factory,
        auth=auth,
        handoff_id=handoff_id,
        staff_id=payload.staff_id,
        queue_name=payload.queue_name,
        note=payload.note,
    )


@router.post(
    "/{handoff_id}/acknowledge",
    response_model=HandoffTaskDetail,
    status_code=status.HTTP_200_OK,
    summary="Explicitly acknowledge an assigned handoff task (persists acknowledged_at)",
)
def acknowledge_handoff_task(
    handoff_id: uuid.UUID,
    payload: HandoffAcknowledgeRequest | None = None,
    auth: AuthContext = Depends(get_current_auth_context),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> HandoffTaskDetail:
    return _handoff_service.acknowledge_handoff(
        session_factory,
        auth=auth,
        handoff_id=handoff_id,
        note=payload.note if payload else None,
    )


@router.post(
    "/{handoff_id}/resolve",
    response_model=HandoffTaskDetail,
    status_code=status.HTTP_200_OK,
    summary="Resolve an acknowledged handoff task with resolution notes",
)
def resolve_handoff_task(
    handoff_id: uuid.UUID,
    payload: HandoffResolveRequest,
    auth: AuthContext = Depends(get_current_auth_context),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> HandoffTaskDetail:
    return _handoff_service.resolve_handoff(
        session_factory,
        auth=auth,
        handoff_id=handoff_id,
        resolution_notes=payload.resolution_notes,
    )
