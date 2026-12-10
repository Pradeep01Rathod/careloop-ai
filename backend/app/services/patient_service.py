"""Business service for synthetic patient registration and multi-factor identification."""

from __future__ import annotations

import uuid

from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.auth import AuthContext
from app.core.exceptions import (
    DatabaseUnavailableError,
    DuplicatePatientError,
    HospitalNotFoundError,
    PatientNotFoundError,
    UnauthorizedError,
)
from app.db.base import utc_now
from app.db.exceptions import DatabaseIntegrityError, sanitize_db_error
from app.db.session import managed_transaction
from app.models import AuditEvent, Patient, PatientConsent
from app.repositories.patient_repository import PatientRepository
from app.schemas.patient import (
    PatientConsentSummary,
    PatientIdentifyRequest,
    PatientIdentifyResponse,
    PatientRegisterRequest,
    PatientResponse,
    PatientSummary,
)


class PatientService:
    """Hospital-scoped patient registration and verified identification workflows."""

    def __init__(self, repo: PatientRepository | None = None) -> None:
        self._repo = repo or PatientRepository()

    def register_patient(
        self,
        session_factory: sessionmaker[Session],
        *,
        auth: AuthContext,
        payload: PatientRegisterRequest,
    ) -> PatientResponse:
        auth.require_hospital(payload.hospital_id)
        auth.require_permission("patients:register")

        mrn = payload.mrn or f"MRN-SYN-{uuid.uuid4().hex[:8].upper()}"
        now = utc_now()

        try:
            with session_factory() as session:
                with managed_transaction(session):
                    hospital = self._repo.get_active_hospital(session, payload.hospital_id)
                    if hospital is None:
                        raise HospitalNotFoundError()

                    existing = self._repo.find_existing_duplicate(
                        session,
                        hospital_id=payload.hospital_id,
                        canonical_phone=payload.phone,
                        mrn=mrn,
                    )
                    if existing is not None:
                        raise DuplicatePatientError(
                            "A patient with the same phone number or MRN already exists in this hospital."
                        )

                    patient = Patient(
                        hospital_id=payload.hospital_id,
                        mrn=mrn,
                        full_name=payload.full_name,
                        phone=payload.phone,
                        date_of_birth=payload.date_of_birth,
                        gender=payload.gender,
                        preferred_language=payload.preferred_language,
                        is_synthetic=True,
                        is_active=True,
                    )
                    self._repo.add_patient(session, patient)
                    session.flush()

                    consent_rows: list[PatientConsent] = []
                    for item in payload.consents:
                        consent_rows.append(
                            PatientConsent(
                                hospital_id=payload.hospital_id,
                                patient_id=patient.id,
                                consent_type=item.consent_type,
                                status=item.status,
                                policy_version=item.policy_version,
                                channel=item.channel,
                                granted_at=now if item.status == "GRANTED" else None,
                                revoked_at=now if item.status == "REVOKED" else None,
                                evidence_ref=item.evidence_ref,
                            )
                        )
                    self._repo.add_consents(session, consent_rows)
                    session.flush()

                    self._repo.add_audit_event(
                        session,
                        AuditEvent(
                            hospital_id=payload.hospital_id,
                            actor_type=auth.actor_type,
                            actor_id=auth.actor_id,
                            event_type="PATIENT_REGISTERED",
                            entity_type="patient",
                            entity_id=patient.id,
                            details={
                                "mrn": patient.mrn,
                                "is_synthetic": True,
                                "consent_count": len(consent_rows),
                            },
                        ),
                    )

                return PatientResponse(
                    patient=PatientSummary.model_validate(patient),
                    consents=[
                        PatientConsentSummary.model_validate(row) for row in consent_rows
                    ],
                )
        except (HospitalNotFoundError, DuplicatePatientError, UnauthorizedError):
            raise
        except (DatabaseIntegrityError, IntegrityError) as exc:
            raise DuplicatePatientError(
                "A patient with the same phone number or MRN already exists in this hospital."
            ) from exc
        except SQLAlchemyError as exc:
            raise DatabaseUnavailableError(
                f"Unable to register patient ({sanitize_db_error(exc).split(':')[0]})."
            ) from exc

    def identify_patient(
        self,
        session_factory: sessionmaker[Session],
        *,
        auth: AuthContext,
        payload: PatientIdentifyRequest,
    ) -> PatientIdentifyResponse:
        auth.require_hospital(payload.hospital_id)
        if auth.actor_type == "STAFF":
            auth.require_permission("patients:identify")
        elif auth.actor_type == "PATIENT":
            auth.require_permission("patients:identify:self")
        else:
            raise UnauthorizedError()

        try:
            with session_factory() as session:
                with managed_transaction(session):
                    hospital = self._repo.get_active_hospital(session, payload.hospital_id)
                    if hospital is None:
                        raise HospitalNotFoundError()

                    patient = self._repo.find_for_identification(
                        session,
                        hospital_id=payload.hospital_id,
                        canonical_phone=payload.phone,
                        mrn=payload.mrn,
                        date_of_birth=payload.date_of_birth,
                    )
                    if patient is None:
                        raise PatientNotFoundError(
                            "No active patient matched the provided verification criteria."
                        )

                    if payload.full_name is not None:
                        provided_name = " ".join(payload.full_name.strip().lower().split())
                        stored_name = " ".join(patient.full_name.strip().lower().split())
                        if provided_name != stored_name:
                            raise PatientNotFoundError(
                                "No active patient matched the provided verification criteria."
                            )

                    if auth.actor_type == "PATIENT" and patient.id != auth.actor_id:
                        raise UnauthorizedError(
                            "Patients may only verify their own patient record."
                        )

                    consents = self._repo.get_patient_consents(
                        session,
                        hospital_id=payload.hospital_id,
                        patient_id=patient.id,
                    )

                    self._repo.add_audit_event(
                        session,
                        AuditEvent(
                            hospital_id=payload.hospital_id,
                            actor_type=auth.actor_type,
                            actor_id=auth.actor_id,
                            event_type="PATIENT_IDENTIFIED",
                            entity_type="patient",
                            entity_id=patient.id,
                            details={"verification_level": "SYNTHETIC_DEMO_MULTI_FACTOR"},
                        ),
                    )

                return PatientIdentifyResponse(
                    verified=True,
                    verification_level="SYNTHETIC_DEMO_MULTI_FACTOR",
                    verification_notice=(
                        "Matched using synthetic demo multi-factor criteria; "
                        "not production-grade clinical or KYC identity proofing."
                    ),
                    patient=PatientSummary.model_validate(patient),
                    consents=[
                        PatientConsentSummary.model_validate(row) for row in consents
                    ],
                )
        except (
            HospitalNotFoundError,
            PatientNotFoundError,
            UnauthorizedError,
        ):
            raise
        except SQLAlchemyError as exc:
            raise DatabaseUnavailableError(
                f"Unable to identify patient ({sanitize_db_error(exc).split(':')[0]})."
            ) from exc
