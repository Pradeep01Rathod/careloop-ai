"""Repository operations with row locking and read-back for appointments."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    ActionIntent,
    Appointment,
    AppointmentSlot,
    AuditEvent,
    Department,
    Doctor,
    Hospital,
    Patient,
    PatientJourney,
)


class AppointmentRepository:
    """Data-access layer for transactional booking, rescheduling, cancellation, and audit."""

    def get_active_hospital(
        self, session: Session, hospital_id: uuid.UUID
    ) -> Hospital | None:
        return session.execute(
            select(Hospital).where(
                Hospital.id == hospital_id,
                Hospital.is_active.is_(True),
            )
        ).scalar_one_or_none()

    def get_active_patient(
        self, session: Session, *, hospital_id: uuid.UUID, patient_id: uuid.UUID
    ) -> Patient | None:
        return session.execute(
            select(Patient).where(
                Patient.id == patient_id,
                Patient.hospital_id == hospital_id,
                Patient.is_active.is_(True),
            )
        ).scalar_one_or_none()

    def get_active_department(
        self, session: Session, *, hospital_id: uuid.UUID, department_id: uuid.UUID
    ) -> Department | None:
        return session.execute(
            select(Department).where(
                Department.id == department_id,
                Department.hospital_id == hospital_id,
                Department.is_active.is_(True),
            )
        ).scalar_one_or_none()

    def get_active_doctor(
        self,
        session: Session,
        *,
        hospital_id: uuid.UUID,
        department_id: uuid.UUID,
        doctor_id: uuid.UUID,
    ) -> Doctor | None:
        return session.execute(
            select(Doctor).where(
                Doctor.id == doctor_id,
                Doctor.hospital_id == hospital_id,
                Doctor.department_id == department_id,
                Doctor.is_active.is_(True),
            )
        ).scalar_one_or_none()

    def get_journey(
        self, session: Session, *, hospital_id: uuid.UUID, journey_id: uuid.UUID
    ) -> PatientJourney | None:
        return session.execute(
            select(PatientJourney).where(
                PatientJourney.id == journey_id,
                PatientJourney.hospital_id == hospital_id,
            )
        ).scalar_one_or_none()

    def get_action_intent_by_key(
        self,
        session: Session,
        *,
        hospital_id: uuid.UUID,
        idempotency_key: str,
    ) -> ActionIntent | None:
        return session.execute(
            select(ActionIntent).where(
                ActionIntent.hospital_id == hospital_id,
                ActionIntent.idempotency_key == idempotency_key,
            )
        ).scalar_one_or_none()

    def lock_slot_for_update(
        self,
        session: Session,
        *,
        hospital_id: uuid.UUID,
        slot_id: uuid.UUID,
    ) -> AppointmentSlot | None:
        return session.execute(
            select(AppointmentSlot)
            .where(
                AppointmentSlot.hospital_id == hospital_id,
                AppointmentSlot.id == slot_id,
            )
            .with_for_update()
        ).scalar_one_or_none()

    def lock_slots_ordered_for_update(
        self,
        session: Session,
        *,
        hospital_id: uuid.UUID,
        slot_ids: list[uuid.UUID],
    ) -> dict[uuid.UUID, AppointmentSlot]:
        """Acquire row locks in deterministic ascending UUID order to prevent deadlocks."""
        ordered_ids = sorted(set(slot_ids), key=str)
        rows = (
            session.execute(
                select(AppointmentSlot)
                .where(
                    AppointmentSlot.hospital_id == hospital_id,
                    AppointmentSlot.id.in_(ordered_ids),
                )
                .order_by(AppointmentSlot.id.asc())
                .with_for_update()
            )
            .scalars()
            .all()
        )
        return {row.id: row for row in rows}

    def get_appointment_by_id(
        self, session: Session, *, appointment_id: uuid.UUID
    ) -> Appointment | None:
        return session.execute(
            select(Appointment).where(Appointment.id == appointment_id)
        ).scalar_one_or_none()

    def list_patient_confirmed_appointments(
        self,
        session: Session,
        *,
        hospital_id: uuid.UUID,
        patient_id: uuid.UUID,
    ) -> list[tuple[Appointment, Hospital, Department, Doctor, AppointmentSlot]]:
        rows = session.execute(
            select(Appointment, Hospital, Department, Doctor, AppointmentSlot)
            .join(Hospital, Hospital.id == Appointment.hospital_id)
            .join(
                Department,
                (Department.hospital_id == Appointment.hospital_id)
                & (Department.id == Appointment.department_id),
            )
            .join(
                Doctor,
                (Doctor.hospital_id == Appointment.hospital_id)
                & (Doctor.id == Appointment.doctor_id),
            )
            .join(
                AppointmentSlot,
                (AppointmentSlot.hospital_id == Appointment.hospital_id)
                & (AppointmentSlot.id == Appointment.slot_id),
            )
            .where(
                Appointment.hospital_id == hospital_id,
                Appointment.patient_id == patient_id,
                Appointment.status == "CONFIRMED",
            )
            .order_by(AppointmentSlot.slot_start.asc())
        ).all()
        return [(r[0], r[1], r[2], r[3], r[4]) for r in rows]

    def lock_appointment_for_update(
        self,
        session: Session,
        *,
        appointment_id: uuid.UUID,
    ) -> Appointment | None:
        return session.execute(
            select(Appointment)
            .where(Appointment.id == appointment_id)
            .with_for_update()
        ).scalar_one_or_none()

    def get_appointment_bundle(
        self,
        session: Session,
        *,
        hospital_id: uuid.UUID,
        appointment_id: uuid.UUID,
    ) -> tuple[Appointment, Hospital, Department, Doctor, AppointmentSlot] | None:
        row = session.execute(
            select(Appointment, Hospital, Department, Doctor, AppointmentSlot)
            .join(Hospital, Hospital.id == Appointment.hospital_id)
            .join(
                Department,
                (Department.hospital_id == Appointment.hospital_id)
                & (Department.id == Appointment.department_id),
            )
            .join(
                Doctor,
                (Doctor.hospital_id == Appointment.hospital_id)
                & (Doctor.id == Appointment.doctor_id),
            )
            .join(
                AppointmentSlot,
                (AppointmentSlot.hospital_id == Appointment.hospital_id)
                & (AppointmentSlot.id == Appointment.slot_id),
            )
            .where(
                Appointment.id == appointment_id,
                Appointment.hospital_id == hospital_id,
            )
        ).one_or_none()
        if row is None:
            return None
        return row[0], row[1], row[2], row[3], row[4]

    def add(self, session: Session, obj: object) -> None:
        session.add(obj)

    def add_audit_event(self, session: Session, event: AuditEvent) -> None:
        session.add(event)
