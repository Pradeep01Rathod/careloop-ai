"""Authenticated patient registration and identification API endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session, sessionmaker

from app.core.auth import AuthContext, get_current_auth_context
from app.db.session import get_db_session_factory
from app.schemas.patient import (
    PatientIdentifyRequest,
    PatientIdentifyResponse,
    PatientRegisterRequest,
    PatientResponse,
)
from app.services.patient_service import PatientService

router = APIRouter(prefix="/api/v1/patients", tags=["Patients"])
_service = PatientService()


@router.post(
    "",
    response_model=PatientResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a synthetic patient (staff-authenticated)",
)
def register_patient(
    payload: PatientRegisterRequest,
    auth: AuthContext = Depends(get_current_auth_context),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> PatientResponse:
    return _service.register_patient(session_factory, auth=auth, payload=payload)


@router.post(
    "/identify",
    response_model=PatientIdentifyResponse,
    status_code=status.HTTP_200_OK,
    summary="Verify patient identity using multi-factor synthetic criteria",
)
def identify_patient(
    payload: PatientIdentifyRequest,
    auth: AuthContext = Depends(get_current_auth_context),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> PatientIdentifyResponse:
    return _service.identify_patient(session_factory, auth=auth, payload=payload)
