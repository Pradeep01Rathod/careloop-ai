"""Business service for hospital, department, doctor, and future slot discovery."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
import uuid

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.exceptions import DatabaseUnavailableError, InvalidInputError
from app.db.base import utc_now
from app.db.exceptions import sanitize_db_error
from app.repositories.hospital_repository import HospitalDiscoveryRepository
from app.schemas.common import IST, to_ist
from app.schemas.discovery import (
    DepartmentListResponse,
    DepartmentSummary,
    DoctorListResponse,
    DoctorSummary,
    HospitalListResponse,
    HospitalSummary,
    SlotListResponse,
    SlotSummary,
)


class DiscoveryService:
    """Read-only discovery operations enforcing active entities and Asia/Kolkata slots."""

    def __init__(self, repo: HospitalDiscoveryRepository | None = None) -> None:
        self._repo = repo or HospitalDiscoveryRepository()

    def list_hospitals(
        self, session_factory: sessionmaker[Session], *, code: str | None = None
    ) -> HospitalListResponse:
        try:
            with session_factory() as session:
                rows = self._repo.list_active_hospitals(session, code=code)
                items = [HospitalSummary.model_validate(row) for row in rows]
                return HospitalListResponse(items=items, total=len(items))
        except SQLAlchemyError as exc:
            raise DatabaseUnavailableError(
                f"Unable to query hospitals ({sanitize_db_error(exc).split(':')[0]})."
            ) from exc

    def list_departments(
        self,
        session_factory: sessionmaker[Session],
        *,
        hospital_id: uuid.UUID | None = None,
        code: str | None = None,
    ) -> DepartmentListResponse:
        try:
            with session_factory() as session:
                rows = self._repo.list_active_departments(
                    session, hospital_id=hospital_id, code=code
                )
                items = [DepartmentSummary.model_validate(row) for row in rows]
                return DepartmentListResponse(items=items, total=len(items))
        except SQLAlchemyError as exc:
            raise DatabaseUnavailableError(
                f"Unable to query departments ({sanitize_db_error(exc).split(':')[0]})."
            ) from exc

    def list_doctors(
        self,
        session_factory: sessionmaker[Session],
        *,
        hospital_id: uuid.UUID | None = None,
        department_id: uuid.UUID | None = None,
        language: str | None = None,
        specialization: str | None = None,
    ) -> DoctorListResponse:
        try:
            with session_factory() as session:
                rows = self._repo.list_active_doctors(
                    session,
                    hospital_id=hospital_id,
                    department_id=department_id,
                    language=language,
                    specialization=specialization,
                )
                items = [DoctorSummary.model_validate(row) for row in rows]
                return DoctorListResponse(items=items, total=len(items))
        except SQLAlchemyError as exc:
            raise DatabaseUnavailableError(
                f"Unable to query doctors ({sanitize_db_error(exc).split(':')[0]})."
            ) from exc

    def list_available_slots(
        self,
        session_factory: sessionmaker[Session],
        *,
        hospital_id: uuid.UUID | None = None,
        department_id: uuid.UUID | None = None,
        doctor_id: uuid.UUID | None = None,
        slot_date: date | None = None,
        limit: int = 200,
    ) -> SlotListResponse:
        if limit < 1 or limit > 500:
            raise InvalidInputError("Slot query limit must be between 1 and 500.")

        range_start_utc: datetime | None = None
        range_end_utc: datetime | None = None
        if slot_date is not None:
            day_start_ist = datetime.combine(slot_date, time.min, tzinfo=IST)
            day_end_ist = day_start_ist + timedelta(days=1)
            range_start_utc = day_start_ist.astimezone(timezone.utc)
            range_end_utc = day_end_ist.astimezone(timezone.utc)

        now_utc = utc_now()
        try:
            with session_factory() as session:
                rows = self._repo.list_available_future_slots(
                    session,
                    now_utc=now_utc,
                    hospital_id=hospital_id,
                    department_id=department_id,
                    doctor_id=doctor_id,
                    range_start_utc=range_start_utc,
                    range_end_utc=range_end_utc,
                    limit=limit,
                )
                items = [
                    SlotSummary(
                        id=row.id,
                        hospital_id=row.hospital_id,
                        department_id=row.department_id,
                        doctor_id=row.doctor_id,
                        slot_start=to_ist(row.slot_start),
                        slot_end=to_ist(row.slot_end),
                        timezone="Asia/Kolkata",
                        status=row.status,
                    )
                    for row in rows
                ]
                return SlotListResponse(items=items, total=len(items), timezone="Asia/Kolkata")
        except SQLAlchemyError as exc:
            raise DatabaseUnavailableError(
                f"Unable to query appointment slots ({sanitize_db_error(exc).split(':')[0]})."
            ) from exc
