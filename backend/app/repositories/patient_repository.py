"""Repository operations for synthetic patients, consents, and audit entries."""

from __future__ import annotations

from datetime import date
import uuid

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.models import AuditEvent, Hospital, Patient, PatientConsent


class PatientRepository:
    """Data-access layer for hospital-scoped patient records and consents."""

    def get_active_hospital(
        self, session: Session, hospital_id: uuid.UUID
    ) -> Hospital | None:
        return session.execute(
            select(Hospital).where(
                Hospital.id == hospital_id,
                Hospital.is_active.is_(True),
            )
        ).scalar_one_or_none()

    def find_existing_duplicate(
        self,
        session: Session,
        *,
        hospital_id: uuid.UUID,
        canonical_phone: str,
        mrn: str | None = None,
    ) -> Patient | None:
        normalized_db_phone = func.regexp_replace(Patient.phone, "[^0-9+]", "", "g")
        conditions = [normalized_db_phone == canonical_phone]
        if mrn:
            conditions.append(Patient.mrn == mrn)
        return session.execute(
            select(Patient).where(
                Patient.hospital_id == hospital_id,
                or_(*conditions),
            )
        ).scalar_one_or_none()

    def find_for_identification(
        self,
        session: Session,
        *,
        hospital_id: uuid.UUID,
        canonical_phone: str | None,
        mrn: str | None,
        date_of_birth: date | None,
    ) -> Patient | None:
        stmt = select(Patient).where(
            Patient.hospital_id == hospital_id,
            Patient.is_active.is_(True),
        )
        if canonical_phone is not None:
            normalized_db_phone = func.regexp_replace(Patient.phone, "[^0-9+]", "", "g")
            stmt = stmt.where(normalized_db_phone == canonical_phone)
        if mrn is not None:
            stmt = stmt.where(Patient.mrn == mrn)
        if date_of_birth is not None:
            stmt = stmt.where(Patient.date_of_birth == date_of_birth)
        return session.execute(stmt).scalar_one_or_none()

    def get_patient_consents(
        self, session: Session, *, hospital_id: uuid.UUID, patient_id: uuid.UUID
    ) -> list[PatientConsent]:
        return list(
            session.execute(
                select(PatientConsent)
                .where(
                    PatientConsent.hospital_id == hospital_id,
                    PatientConsent.patient_id == patient_id,
                )
                .order_by(PatientConsent.created_at.desc())
            )
            .scalars()
            .all()
        )

    def add_patient(self, session: Session, patient: Patient) -> None:
        session.add(patient)

    def add_consents(self, session: Session, consents: list[PatientConsent]) -> None:
        if consents:
            session.add_all(consents)

    def add_audit_event(self, session: Session, event: AuditEvent) -> None:
        session.add(event)
