"""Repository queries for active hospitals, departments, doctors, and future slots."""

from __future__ import annotations

from datetime import datetime
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AppointmentSlot, Department, Doctor, Hospital


class HospitalDiscoveryRepository:
    """Read-only repository enforcing active-entity and future-availability invariants."""

    def list_active_hospitals(
        self,
        session: Session,
        *,
        code: str | None = None,
    ) -> list[Hospital]:
        stmt = select(Hospital).where(Hospital.is_active.is_(True))
        if code:
            stmt = stmt.where(Hospital.code == code.strip())
        stmt = stmt.order_by(Hospital.name.asc())
        return list(session.execute(stmt).scalars().all())

    def get_active_hospital(
        self, session: Session, hospital_id: uuid.UUID
    ) -> Hospital | None:
        return session.execute(
            select(Hospital).where(
                Hospital.id == hospital_id,
                Hospital.is_active.is_(True),
            )
        ).scalar_one_or_none()

    def get_active_hospital_by_code(
        self, session: Session, code: str
    ) -> Hospital | None:
        return session.execute(
            select(Hospital).where(
                Hospital.code == code.strip(),
                Hospital.is_active.is_(True),
            )
        ).scalar_one_or_none()

    def list_active_departments(
        self,
        session: Session,
        *,
        hospital_id: uuid.UUID | None = None,
        code: str | None = None,
    ) -> list[Department]:
        stmt = (
            select(Department)
            .join(Hospital, Hospital.id == Department.hospital_id)
            .where(
                Hospital.is_active.is_(True),
                Department.is_active.is_(True),
            )
        )
        if hospital_id is not None:
            stmt = stmt.where(Department.hospital_id == hospital_id)
        if code:
            stmt = stmt.where(Department.code == code.strip())
        stmt = stmt.order_by(Department.name.asc())
        return list(session.execute(stmt).scalars().all())

    def list_active_doctors(
        self,
        session: Session,
        *,
        hospital_id: uuid.UUID | None = None,
        department_id: uuid.UUID | None = None,
        language: str | None = None,
        specialization: str | None = None,
    ) -> list[Doctor]:
        stmt = (
            select(Doctor)
            .join(Hospital, Hospital.id == Doctor.hospital_id)
            .join(
                Department,
                (Department.hospital_id == Doctor.hospital_id)
                & (Department.id == Doctor.department_id),
            )
            .where(
                Hospital.is_active.is_(True),
                Department.is_active.is_(True),
                Doctor.is_active.is_(True),
            )
        )
        if hospital_id is not None:
            stmt = stmt.where(Doctor.hospital_id == hospital_id)
        if department_id is not None:
            stmt = stmt.where(Doctor.department_id == department_id)
        if specialization:
            stmt = stmt.where(Doctor.specialization.ilike(f"%{specialization.strip()}%"))
        if language:
            stmt = stmt.where(Doctor.languages_spoken.contains([language.strip().lower()]))
        stmt = stmt.order_by(Doctor.full_name.asc())
        return list(session.execute(stmt).scalars().all())

    def list_available_future_slots(
        self,
        session: Session,
        *,
        now_utc: datetime,
        hospital_id: uuid.UUID | None = None,
        department_id: uuid.UUID | None = None,
        doctor_id: uuid.UUID | None = None,
        range_start_utc: datetime | None = None,
        range_end_utc: datetime | None = None,
        limit: int = 200,
    ) -> list[AppointmentSlot]:
        effective_start = now_utc
        if range_start_utc is not None and range_start_utc > effective_start:
            effective_start = range_start_utc

        stmt = (
            select(AppointmentSlot)
            .join(Hospital, Hospital.id == AppointmentSlot.hospital_id)
            .join(
                Department,
                (Department.hospital_id == AppointmentSlot.hospital_id)
                & (Department.id == AppointmentSlot.department_id),
            )
            .join(
                Doctor,
                (Doctor.hospital_id == AppointmentSlot.hospital_id)
                & (Doctor.id == AppointmentSlot.doctor_id),
            )
            .where(
                Hospital.is_active.is_(True),
                Department.is_active.is_(True),
                Doctor.is_active.is_(True),
                AppointmentSlot.status == "AVAILABLE",
                AppointmentSlot.slot_start > effective_start,
            )
        )
        if hospital_id is not None:
            stmt = stmt.where(AppointmentSlot.hospital_id == hospital_id)
        if department_id is not None:
            stmt = stmt.where(AppointmentSlot.department_id == department_id)
        if doctor_id is not None:
            stmt = stmt.where(AppointmentSlot.doctor_id == doctor_id)
        if range_end_utc is not None:
            stmt = stmt.where(AppointmentSlot.slot_start < range_end_utc)

        stmt = stmt.order_by(AppointmentSlot.slot_start.asc()).limit(limit)
        return list(session.execute(stmt).scalars().all())
