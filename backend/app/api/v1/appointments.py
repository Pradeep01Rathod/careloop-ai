"""Authenticated transactional appointment endpoints."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Header, Response, status
from sqlalchemy.orm import Session, sessionmaker

from app.core.auth import AuthContext, get_current_auth_context
from app.core.config import Settings, get_settings
from app.core.fault_injection import active_fault_scope, parse_fault_header
from app.db.session import get_db_session_factory
from app.schemas.appointment import (
    AppointmentBookRequest,
    AppointmentBookingResponse,
    AppointmentCancelRequest,
    AppointmentCancelResponse,
    AppointmentReadResponse,
    AppointmentRescheduleRequest,
    AppointmentRescheduleResponse,
)
from app.services.appointment_service import AppointmentService, resolve_idempotency_key

router = APIRouter(prefix="/api/v1/appointments", tags=["Appointments"])
_service = AppointmentService()


@router.post(
    "",
    response_model=AppointmentBookingResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Atomically book an appointment with durable action intent and read-back",
)
def book_appointment(
    payload: AppointmentBookRequest,
    response: Response,
    idempotency_key_header: str | None = Header(default=None, alias="Idempotency-Key"),
    fault_header: str | None = Header(default=None, alias="X-CareLoop-Fault"),
    auth: AuthContext = Depends(get_current_auth_context),
    settings: Settings = Depends(get_settings),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> AppointmentBookingResponse:
    faults = parse_fault_header(fault_header, auth=auth, settings=settings)
    resolved_key = resolve_idempotency_key(
        idempotency_key_header, payload.idempotency_key
    )
    with active_fault_scope(faults):
        result = _service.book_appointment(
            session_factory,
            auth=auth,
            payload=payload,
            idempotency_key=resolved_key,
        )
    if result.idempotent_replay:
        response.status_code = status.HTTP_200_OK
    return result


@router.get(
    "/{appointment_id}",
    response_model=AppointmentReadResponse,
    status_code=status.HTTP_200_OK,
    summary="Retrieve an appointment (hospital and ownership enforced)",
)
def get_appointment(
    appointment_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_auth_context),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> AppointmentReadResponse:
    return _service.get_appointment(
        session_factory, auth=auth, appointment_id=appointment_id
    )


@router.post(
    "/{appointment_id}/reschedule",
    response_model=AppointmentRescheduleResponse,
    status_code=status.HTTP_200_OK,
    summary="Atomically reschedule an appointment using deterministic slot lock ordering",
)
def reschedule_appointment(
    appointment_id: uuid.UUID,
    payload: AppointmentRescheduleRequest,
    idempotency_key_header: str | None = Header(default=None, alias="Idempotency-Key"),
    fault_header: str | None = Header(default=None, alias="X-CareLoop-Fault"),
    auth: AuthContext = Depends(get_current_auth_context),
    settings: Settings = Depends(get_settings),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> AppointmentRescheduleResponse:
    faults = parse_fault_header(fault_header, auth=auth, settings=settings)
    resolved_key = resolve_idempotency_key(
        idempotency_key_header, payload.idempotency_key
    )
    with active_fault_scope(faults):
        return _service.reschedule_appointment(
            session_factory,
            auth=auth,
            appointment_id=appointment_id,
            payload=payload,
            idempotency_key=resolved_key,
        )


@router.post(
    "/{appointment_id}/cancel",
    response_model=AppointmentCancelResponse,
    status_code=status.HTTP_200_OK,
    summary="Atomically cancel an appointment and release its slot",
)
def cancel_appointment(
    appointment_id: uuid.UUID,
    payload: AppointmentCancelRequest | None = None,
    idempotency_key_header: str | None = Header(default=None, alias="Idempotency-Key"),
    fault_header: str | None = Header(default=None, alias="X-CareLoop-Fault"),
    auth: AuthContext = Depends(get_current_auth_context),
    settings: Settings = Depends(get_settings),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> AppointmentCancelResponse:
    faults = parse_fault_header(fault_header, auth=auth, settings=settings)
    effective_payload = payload or AppointmentCancelRequest()
    resolved_key = resolve_idempotency_key(
        idempotency_key_header, effective_payload.idempotency_key
    )
    with active_fault_scope(faults):
        return _service.cancel_appointment(
            session_factory,
            auth=auth,
            appointment_id=appointment_id,
            payload=effective_payload,
            idempotency_key=resolved_key,
        )
