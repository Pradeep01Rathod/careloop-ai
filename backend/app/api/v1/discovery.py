"""Public catalog discovery endpoints for hospitals, departments, doctors, and slots."""

from __future__ import annotations

from datetime import date
import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session, sessionmaker

from app.db.session import get_db_session_factory
from app.schemas.discovery import (
    DepartmentListResponse,
    DoctorListResponse,
    HospitalListResponse,
    SlotListResponse,
)
from app.services.discovery_service import DiscoveryService

router = APIRouter(prefix="/api/v1", tags=["Discovery"])
_service = DiscoveryService()


@router.get("/hospitals", response_model=HospitalListResponse, summary="List active hospitals")
def list_hospitals(
    code: str | None = Query(default=None, description="Exact hospital code filter"),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> HospitalListResponse:
    return _service.list_hospitals(session_factory, code=code)


@router.get(
    "/departments",
    response_model=DepartmentListResponse,
    summary="List active departments",
)
def list_departments(
    hospital_id: uuid.UUID | None = Query(default=None),
    code: str | None = Query(default=None, description="Exact department code filter"),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> DepartmentListResponse:
    return _service.list_departments(session_factory, hospital_id=hospital_id, code=code)


@router.get("/doctors", response_model=DoctorListResponse, summary="List active doctors")
def list_doctors(
    hospital_id: uuid.UUID | None = Query(default=None),
    department_id: uuid.UUID | None = Query(default=None),
    language: str | None = Query(default=None, description="Filter by spoken language code"),
    specialization: str | None = Query(default=None, description="Case-insensitive substring match"),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> DoctorListResponse:
    return _service.list_doctors(
        session_factory,
        hospital_id=hospital_id,
        department_id=department_id,
        language=language,
        specialization=specialization,
    )


@router.get(
    "/slots",
    response_model=SlotListResponse,
    summary="List available future appointment slots (Asia/Kolkata)",
)
def list_slots(
    hospital_id: uuid.UUID | None = Query(default=None),
    department_id: uuid.UUID | None = Query(default=None),
    doctor_id: uuid.UUID | None = Query(default=None),
    date_ist: date | None = Query(
        default=None,
        alias="date",
        description="Filter slots on this Asia/Kolkata calendar date (YYYY-MM-DD)",
    ),
    limit: int = Query(default=200, ge=1, le=500),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> SlotListResponse:
    return _service.list_available_slots(
        session_factory,
        hospital_id=hospital_id,
        department_id=department_id,
        doctor_id=doctor_id,
        slot_date=date_ist,
        limit=limit,
    )
