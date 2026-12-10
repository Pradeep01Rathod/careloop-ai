"""Protected APIs for durable action inspection, journeys, and recovery tasks."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Header, Query, status
from sqlalchemy.orm import Session, sessionmaker

from app.core.auth import AuthContext, get_current_auth_context
from app.core.config import Settings, get_settings
from app.core.fault_injection import active_fault_scope, parse_fault_header
from app.db.session import get_db_session_factory
from app.schemas.recovery import (
    ActionIntentResponse,
    PatientJourneyResponse,
    RecoveryRetryResponse,
    RecoveryTaskListResponse,
    RecoveryTaskSummary,
)
from app.services.recovery_service import RecoveryService

router = APIRouter(prefix="/api/v1", tags=["Recovery & Observability"])
_service = RecoveryService()


@router.get(
    "/actions/{action_id}",
    response_model=ActionIntentResponse,
    status_code=status.HTTP_200_OK,
    summary="Inspect durable action intent status and linked recovery/handoff state",
)
def get_action_intent(
    action_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_auth_context),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> ActionIntentResponse:
    return _service.get_action_status(session_factory, auth=auth, action_id=action_id)


@router.get(
    "/journeys/{journey_id}",
    response_model=PatientJourneyResponse,
    status_code=status.HTTP_200_OK,
    summary="Inspect patient journey state, actions, recovery tasks, and handoffs",
)
def get_patient_journey(
    journey_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_auth_context),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> PatientJourneyResponse:
    return _service.get_journey_status(session_factory, auth=auth, journey_id=journey_id)


@router.get(
    "/recovery/tasks",
    response_model=RecoveryTaskListResponse,
    status_code=status.HTTP_200_OK,
    summary="List recovery ledger tasks for the authenticated hospital (staff only)",
)
def list_recovery_tasks(
    resolution_status: str | None = Query(default=None),
    failure_category: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=200),
    auth: AuthContext = Depends(get_current_auth_context),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> RecoveryTaskListResponse:
    return _service.list_recovery_tasks(
        session_factory,
        auth=auth,
        resolution_status=resolution_status,
        failure_category=failure_category,
        limit=limit,
    )


@router.get(
    "/recovery/tasks/{task_id}",
    response_model=RecoveryTaskSummary,
    status_code=status.HTTP_200_OK,
    summary="Get a single recovery ledger task (staff only)",
)
def get_recovery_task(
    task_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_auth_context),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> RecoveryTaskSummary:
    return _service.get_recovery_task(session_factory, auth=auth, task_id=task_id)


@router.post(
    "/recovery/tasks/{task_id}/retry",
    response_model=RecoveryRetryResponse,
    status_code=status.HTTP_200_OK,
    summary="Trigger evidence-based recovery reconciliation for a task (authorized staff only)",
)
def retry_recovery_task(
    task_id: uuid.UUID,
    fault_header: str | None = Header(default=None, alias="X-CareLoop-Fault"),
    auth: AuthContext = Depends(get_current_auth_context),
    settings: Settings = Depends(get_settings),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> RecoveryRetryResponse:
    faults = parse_fault_header(fault_header, auth=auth, settings=settings)
    with active_fault_scope(faults):
        return _service.manual_retry_task(
            session_factory, auth=auth, task_id=task_id, settings=settings
        )
