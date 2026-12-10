"""Transactional appointment engine with durable TX0->TX1->TX2 action lifecycle."""

from __future__ import annotations

import hashlib
import json
from typing import Any
import uuid

from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.auth import AuthContext
from app.core.config import get_settings
from app.core.exceptions import (
    AppointmentNotFoundError,
    AppointmentStateError,
    ConcurrentBookingConflictError,
    DatabaseUnavailableError,
    DepartmentNotFoundError,
    DoctorNotFoundError,
    DuplicateBookingError,
    HospitalNotFoundError,
    IdempotencyConflictError,
    InvalidInputError,
    PatientNotFoundError,
    SlotUnavailableError,
    UnauthorizedError,
    UnknownTransactionOutcomeError,
)
from app.core.fault_injection import InjectedFaultError, maybe_inject_fault
from app.db.base import utc_now
from app.db.exceptions import DatabaseError, DatabaseIntegrityError, sanitize_db_error
from app.db.session import managed_transaction
from app.models import (
    ActionIntent,
    Appointment,
    AppointmentSlot,
    AuditEvent,
    Department,
    Doctor,
    Hospital,
    PatientJourney,
)
from app.repositories.appointment_repository import AppointmentRepository
from app.repositories.recovery_repository import RecoveryRepository
from app.schemas.appointment import (
    AppointmentBookRequest,
    AppointmentBookingResponse,
    AppointmentCancelRequest,
    AppointmentCancelResponse,
    AppointmentDepartmentInfo,
    AppointmentDoctorInfo,
    AppointmentHospitalInfo,
    AppointmentReadResponse,
    AppointmentRescheduleRequest,
    AppointmentRescheduleResponse,
    AppointmentSlotInfo,
)
from app.schemas.common import to_ist


def resolve_idempotency_key(
    header_key: str | None, body_key: str | None
) -> str:
    """Resolve and validate required idempotency key from header or body."""
    h = header_key.strip() if header_key else None
    b = body_key.strip() if body_key else None
    if h and b and h != b:
        raise InvalidInputError(
            "Idempotency-Key header and body idempotency_key must match when both are supplied."
        )
    key = h or b
    if not key:
        raise InvalidInputError(
            "An Idempotency-Key header (or idempotency_key field) is required."
        )
    if len(key) > 128:
        raise InvalidInputError("Idempotency key must not exceed 128 characters.")
    return key


def compute_request_fingerprint(action_type: str, payload: dict[str, Any]) -> str:
    """Compute deterministic SHA-256 request fingerprint for idempotency conflict checks."""
    canonical = json.dumps(
        {"action_type": action_type, **payload},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(canonical).hexdigest()}"


def _extract_constraint_name(exc: Exception) -> str:
    cause = getattr(exc, "__cause__", None)
    orig = getattr(cause, "orig", None) if cause is not None else getattr(exc, "orig", None)
    diag = getattr(orig, "diag", None)
    name = getattr(diag, "constraint_name", None)
    if isinstance(name, str) and name:
        return name
    return str(exc)


def _to_appointment_read_response(
    bundle: tuple[Appointment, Hospital, Department, Doctor, AppointmentSlot],
) -> AppointmentReadResponse:
    appt, hosp, dept, doc, slot = bundle
    return AppointmentReadResponse(
        id=appt.id,
        booking_reference=appt.booking_reference,
        status=appt.status,
        hospital_id=appt.hospital_id,
        patient_id=appt.patient_id,
        journey_id=appt.journey_id,
        rescheduled_from_appointment_id=appt.rescheduled_from_appointment_id,
        reason_for_visit=appt.reason_for_visit,
        booked_at=to_ist(appt.booked_at),
        cancelled_at=to_ist(appt.cancelled_at) if appt.cancelled_at else None,
        cancellation_reason=appt.cancellation_reason,
        hospital=AppointmentHospitalInfo(
            id=hosp.id,
            code=hosp.code,
            name=hosp.name,
            timezone=hosp.timezone,
        ),
        department=AppointmentDepartmentInfo(
            id=dept.id,
            code=dept.code,
            name=dept.name,
            floor_location=dept.floor_location,
        ),
        doctor=AppointmentDoctorInfo(
            id=doc.id,
            employee_code=doc.employee_code,
            full_name=doc.full_name,
            specialization=doc.specialization,
            consultation_duration_minutes=doc.consultation_duration_minutes,
        ),
        slot=AppointmentSlotInfo(
            id=slot.id,
            slot_start=to_ist(slot.slot_start),
            slot_end=to_ist(slot.slot_end),
            timezone="Asia/Kolkata",
            status=slot.status,
        ),
    )


class AppointmentService:
    """Deterministic verified-commit appointment service with durable recovery hooks."""

    def __init__(
        self,
        repo: AppointmentRepository | None = None,
        recovery_repo: RecoveryRepository | None = None,
    ) -> None:
        self._repo = repo or AppointmentRepository()
        self._recovery_repo = recovery_repo or RecoveryRepository()

    def _mark_intent_final_failed(
        self,
        session_factory: sessionmaker[Session],
        *,
        hospital_id: uuid.UUID,
        action_intent_id: uuid.UUID,
        error_code: str,
        error_detail: str,
    ) -> None:
        """Best-effort update marking a definitively rejected intent as FAILED."""
        try:
            with session_factory() as session:
                with managed_transaction(session):
                    intent = session.get(ActionIntent, action_intent_id)
                    if intent is not None and intent.hospital_id == hospital_id:
                        if intent.execution_status in {"PENDING", "IN_PROGRESS"}:
                            intent.execution_status = "FAILED"
                            payload_copy = dict(intent.payload or {})
                            payload_copy["logical_state"] = "FAILED_FINAL"
                            intent.payload = payload_copy
                            intent.error_code = error_code[:64]
                            intent.error_detail = error_detail[:300]
        except Exception:
            pass

    def _record_uncertain_outcome(
        self,
        session_factory: sessionmaker[Session],
        *,
        hospital_id: uuid.UUID,
        journey_id: uuid.UUID,
        action_intent_id: uuid.UUID,
        idempotency_key: str,
        workflow_state: str,
        failure_category: str,
        error_code: str,
        reason: str,
    ) -> uuid.UUID | None:
        """Persist COMMIT_UNKNOWN and enqueue a durable RecoveryTask when DB is reachable."""
        max_retries = get_settings().recovery_max_retries
        try:
            with session_factory() as fallback_session:
                with managed_transaction(fallback_session):
                    intent = fallback_session.get(ActionIntent, action_intent_id)
                    if intent is not None and intent.hospital_id == hospital_id:
                        if intent.execution_status != "VERIFIED_COMMITTED":
                            intent.execution_status = "COMMIT_UNKNOWN"
                            payload_copy = dict(intent.payload or {})
                            payload_copy["logical_state"] = "COMMIT_UNKNOWN"
                            intent.payload = payload_copy
                            intent.error_code = error_code[:64]
                            intent.error_detail = reason[:300]

                    task = self._recovery_repo.upsert_recovery_task(
                        fallback_session,
                        hospital_id=hospital_id,
                        journey_id=journey_id,
                        action_intent_id=action_intent_id,
                        workflow_state=workflow_state,
                        action_execution_status="COMMIT_UNKNOWN",
                        idempotency_key=idempotency_key,
                        max_retries=max_retries,
                        failure_category=failure_category,
                        next_retry_at=utc_now(),
                        last_error=reason[:300],
                    )
                    self._recovery_repo.add_audit_event(
                        fallback_session,
                        AuditEvent(
                            hospital_id=hospital_id,
                            journey_id=journey_id,
                            actor_type="SYSTEM",
                            actor_id=None,
                            event_type="RECOVERY_TASK_ENQUEUED",
                            entity_type="recovery_task",
                            entity_id=task.id,
                            idempotency_key=idempotency_key,
                            details={
                                "action_intent_id": str(action_intent_id),
                                "failure_category": failure_category,
                                "error_code": error_code,
                            },
                        ),
                    )
                    return task.id
        except Exception:
            # If DB is unreachable right now, durable ActionIntent from TX0 remains
            # in PENDING/IN_PROGRESS and will be discovered by the periodic reconciler.
            return None

    def _mark_intent_commit_unknown(
        self,
        session_factory: sessionmaker[Session],
        *,
        hospital_id: uuid.UUID,
        action_intent_id: uuid.UUID,
        reason: str,
    ) -> None:
        """Mark intent COMMIT_UNKNOWN and enqueue recovery task."""
        with session_factory() as s:
            intent = s.get(ActionIntent, action_intent_id)
            if intent is None or intent.hospital_id != hospital_id:
                return
            journey_id = intent.journey_id
            idempotency_key = intent.idempotency_key
        self._record_uncertain_outcome(
            session_factory,
            hospital_id=hospital_id,
            journey_id=journey_id,
            action_intent_id=action_intent_id,
            idempotency_key=idempotency_key,
            workflow_state="COMMIT_UNKNOWN",
            failure_category="COMMIT_UNKNOWN",
            error_code="POST_COMMIT_VERIFICATION_FAILED",
            reason=reason,
        )

    def _verify_booking_readback(
        self,
        session_factory: sessionmaker[Session],
        *,
        hospital_id: uuid.UUID,
        appointment_id: uuid.UUID,
        slot_id: uuid.UUID,
        action_intent_id: uuid.UUID,
    ) -> AppointmentReadResponse:
        """Read back committed booking in a fresh transaction before confirming."""
        maybe_inject_fault("AFTER_COMMIT_BEFORE_READBACK")
        with session_factory() as verify_session:
            with managed_transaction(verify_session):
                bundle = self._repo.get_appointment_bundle(
                    verify_session,
                    hospital_id=hospital_id,
                    appointment_id=appointment_id,
                )
                if bundle is None:
                    raise UnknownTransactionOutcomeError(
                        "Booked appointment could not be verified on post-commit read-back."
                    )
                appt, _hosp, _dept, _doc, slot = bundle
                if (
                    appt.status != "CONFIRMED"
                    or slot.id != slot_id
                    or slot.status != "BOOKED"
                ):
                    raise UnknownTransactionOutcomeError(
                        "Booked appointment state failed post-commit read-back verification."
                    )
                intent = verify_session.get(ActionIntent, action_intent_id)
                if intent is None or intent.hospital_id != hospital_id:
                    raise UnknownTransactionOutcomeError(
                        "Action intent missing during post-commit read-back verification."
                    )
                intent.execution_status = "VERIFIED_COMMITTED"
                intent.verified_at = utc_now()
                payload_copy = dict(intent.payload or {})
                payload_copy["logical_state"] = "VERIFIED_COMMITTED"
                intent.payload = payload_copy
                return _to_appointment_read_response(bundle)

    def _verify_reschedule_readback(
        self,
        session_factory: sessionmaker[Session],
        *,
        hospital_id: uuid.UUID,
        old_appointment_id: uuid.UUID,
        old_slot_id: uuid.UUID,
        new_appointment_id: uuid.UUID,
        new_slot_id: uuid.UUID,
        action_intent_id: uuid.UUID,
    ) -> AppointmentReadResponse:
        """Read back both old and new appointment/slot states in a fresh transaction."""
        maybe_inject_fault("AFTER_COMMIT_BEFORE_READBACK")
        with session_factory() as verify_session:
            with managed_transaction(verify_session):
                old_appt = self._repo.get_appointment_by_id(
                    verify_session, appointment_id=old_appointment_id
                )
                old_slot = verify_session.get(AppointmentSlot, old_slot_id)
                new_bundle = self._repo.get_appointment_bundle(
                    verify_session,
                    hospital_id=hospital_id,
                    appointment_id=new_appointment_id,
                )
                if (
                    old_appt is None
                    or old_appt.status != "RESCHEDULED"
                    or old_slot is None
                    or old_slot.status != "AVAILABLE"
                    or new_bundle is None
                ):
                    raise UnknownTransactionOutcomeError(
                        "Rescheduled appointment failed post-commit read-back verification."
                    )
                new_appt, _hosp, _dept, _doc, new_slot = new_bundle
                if (
                    new_appt.status != "CONFIRMED"
                    or new_appt.rescheduled_from_appointment_id != old_appointment_id
                    or new_slot.id != new_slot_id
                    or new_slot.status != "BOOKED"
                ):
                    raise UnknownTransactionOutcomeError(
                        "Rescheduled appointment state mismatch during post-commit read-back."
                    )
                intent = verify_session.get(ActionIntent, action_intent_id)
                if intent is None or intent.hospital_id != hospital_id:
                    raise UnknownTransactionOutcomeError(
                        "Action intent missing during reschedule verification."
                    )
                intent.execution_status = "VERIFIED_COMMITTED"
                intent.verified_at = utc_now()
                payload_copy = dict(intent.payload or {})
                payload_copy["logical_state"] = "VERIFIED_COMMITTED"
                intent.payload = payload_copy
                return _to_appointment_read_response(new_bundle)

    def _verify_cancel_readback(
        self,
        session_factory: sessionmaker[Session],
        *,
        hospital_id: uuid.UUID,
        appointment_id: uuid.UUID,
        slot_id: uuid.UUID,
        action_intent_id: uuid.UUID,
    ) -> AppointmentReadResponse:
        """Read back cancelled appointment and released slot in a fresh transaction."""
        maybe_inject_fault("AFTER_COMMIT_BEFORE_READBACK")
        with session_factory() as verify_session:
            with managed_transaction(verify_session):
                bundle = self._repo.get_appointment_bundle(
                    verify_session,
                    hospital_id=hospital_id,
                    appointment_id=appointment_id,
                )
                if bundle is None:
                    raise UnknownTransactionOutcomeError(
                        "Cancelled appointment failed post-commit read-back verification."
                    )
                appt, _hosp, _dept, _doc, slot = bundle
                if (
                    appt.status != "CANCELLED"
                    or appt.cancelled_at is None
                    or slot.id != slot_id
                    or slot.status != "AVAILABLE"
                ):
                    raise UnknownTransactionOutcomeError(
                        "Cancelled appointment state failed post-commit read-back verification."
                    )
                intent = verify_session.get(ActionIntent, action_intent_id)
                if intent is None or intent.hospital_id != hospital_id:
                    raise UnknownTransactionOutcomeError(
                        "Action intent missing during cancellation verification."
                    )
                intent.execution_status = "VERIFIED_COMMITTED"
                intent.verified_at = utc_now()
                payload_copy = dict(intent.payload or {})
                payload_copy["logical_state"] = "VERIFIED_COMMITTED"
                intent.payload = payload_copy
                return _to_appointment_read_response(bundle)

    def _replay_action_intent(
        self,
        session_factory: sessionmaker[Session],
        *,
        hospital_id: uuid.UUID,
        idempotency_key: str,
        expected_action_type: str,
        fingerprint: str,
    ) -> ActionIntent | None:
        """Look up existing ActionIntent and enforce fingerprint and status checks."""
        with session_factory() as session:
            existing = self._repo.get_action_intent_by_key(
                session,
                hospital_id=hospital_id,
                idempotency_key=idempotency_key,
            )
            if existing is None:
                return None
            if (
                existing.action_type != expected_action_type
                or existing.request_fingerprint != fingerprint
            ):
                raise IdempotencyConflictError()
            if existing.execution_status in {"IN_PROGRESS", "PENDING", "COMMIT_UNKNOWN"}:
                raise UnknownTransactionOutcomeError(
                    "A prior request with this idempotency key has an unverified transaction outcome.",
                    details={"action_intent_id": str(existing.id)},
                )
            if existing.execution_status == "FAILED":
                if existing.error_code == "SLOT_UNAVAILABLE":
                    raise SlotUnavailableError(existing.error_detail)
                if existing.error_code == "DUPLICATE_BOOKING":
                    raise DuplicateBookingError(existing.error_detail)
                if existing.error_code == "CONCURRENT_BOOKING_CONFLICT":
                    raise ConcurrentBookingConflictError(existing.error_detail)
                if existing.error_code == "DOCTOR_NOT_FOUND":
                    raise DoctorNotFoundError(existing.error_detail)
                raise AppointmentStateError(
                    existing.error_detail
                    or "A prior request with this idempotency key failed permanently."
                )
            return existing

    def _load_replay_booking(
        self,
        session_factory: sessionmaker[Session],
        *,
        existing_intent: ActionIntent,
    ) -> AppointmentBookingResponse:
        if existing_intent.result_entity_id is None:
            raise UnknownTransactionOutcomeError(
                details={"action_intent_id": str(existing_intent.id)}
            )
        with session_factory() as session:
            bundle = self._repo.get_appointment_bundle(
                session,
                hospital_id=existing_intent.hospital_id,
                appointment_id=existing_intent.result_entity_id,
            )
            if bundle is None:
                raise UnknownTransactionOutcomeError(
                    details={"action_intent_id": str(existing_intent.id)}
                )
            return AppointmentBookingResponse(
                verified=True,
                verification_status="VERIFIED_COMMITTED",
                idempotent_replay=True,
                action_intent_id=existing_intent.id,
                idempotency_key=existing_intent.idempotency_key,
                appointment=_to_appointment_read_response(bundle),
            )

    def book_appointment(
        self,
        session_factory: sessionmaker[Session],
        *,
        auth: AuthContext,
        payload: AppointmentBookRequest,
        idempotency_key: str,
    ) -> AppointmentBookingResponse:
        auth.require_patient_scope(
            target_hospital_id=payload.hospital_id,
            target_patient_id=payload.patient_id,
            staff_permission="appointments:create",
            self_permission="appointments:create:self",
        )

        fingerprint = compute_request_fingerprint(
            "BOOK_APPOINTMENT",
            {
                "hospital_id": payload.hospital_id,
                "patient_id": payload.patient_id,
                "department_id": payload.department_id,
                "doctor_id": payload.doctor_id,
                "slot_id": payload.slot_id,
                "reason_for_visit": payload.reason_for_visit,
                "channel": payload.channel,
            },
        )

        try:
            existing = self._replay_action_intent(
                session_factory,
                hospital_id=payload.hospital_id,
                idempotency_key=idempotency_key,
                expected_action_type="BOOK_APPOINTMENT",
                fingerprint=fingerprint,
            )
            if existing is not None:
                return self._load_replay_booking(session_factory, existing_intent=existing)
        except (
            IdempotencyConflictError,
            UnknownTransactionOutcomeError,
            AppointmentStateError,
            SlotUnavailableError,
            DuplicateBookingError,
            ConcurrentBookingConflictError,
            DoctorNotFoundError,
        ):
            raise
        except SQLAlchemyError as exc:
            raise DatabaseUnavailableError(
                f"Database unavailable while checking idempotency ({sanitize_db_error(exc).split(':')[0]})."
            ) from exc

        planned_appointment_id = uuid.uuid4()
        planned_booking_ref = f"CL-{uuid.uuid4().hex[:8].upper()}"
        durable_intent_id: uuid.UUID | None = None
        durable_journey_id: uuid.UUID | None = None

        # TX0: Persist durable ActionIntent BEFORE executing hospital mutation
        try:
            with session_factory() as session:
                with managed_transaction(session):
                    if self._repo.get_active_hospital(session, payload.hospital_id) is None:
                        raise HospitalNotFoundError()
                    if (
                        self._repo.get_active_patient(
                            session,
                            hospital_id=payload.hospital_id,
                            patient_id=payload.patient_id,
                        )
                        is None
                    ):
                        raise PatientNotFoundError()
                    if (
                        self._repo.get_active_department(
                            session,
                            hospital_id=payload.hospital_id,
                            department_id=payload.department_id,
                        )
                        is None
                    ):
                        raise DepartmentNotFoundError()
                    if (
                        self._repo.get_active_doctor(
                            session,
                            hospital_id=payload.hospital_id,
                            department_id=payload.department_id,
                            doctor_id=payload.doctor_id,
                        )
                        is None
                    ):
                        raise DoctorNotFoundError(
                            "Active doctor not found in the specified hospital and department."
                        )

                    journey: PatientJourney | None
                    if payload.journey_id is not None:
                        journey = self._repo.get_journey(
                            session,
                            hospital_id=payload.hospital_id,
                            journey_id=payload.journey_id,
                        )
                        if journey is None:
                            raise InvalidInputError(
                                "Referenced journey_id was not found in this hospital."
                            )
                        if (
                            journey.patient_id is not None
                            and journey.patient_id != payload.patient_id
                        ):
                            raise UnauthorizedError(
                                "Referenced journey belongs to a different patient."
                            )
                        journey.patient_id = payload.patient_id
                    else:
                        journey = PatientJourney(
                            hospital_id=payload.hospital_id,
                            patient_id=payload.patient_id,
                            channel=payload.channel,
                            current_state="INTENT_CAPTURED",
                            intent_type="BOOK_APPOINTMENT",
                        )
                        self._repo.add(session, journey)
                        session.flush()

                    intent = ActionIntent(
                        hospital_id=payload.hospital_id,
                        journey_id=journey.id,
                        patient_id=payload.patient_id,
                        action_type="BOOK_APPOINTMENT",
                        idempotency_key=idempotency_key,
                        request_fingerprint=fingerprint,
                        execution_status="PENDING",
                        payload={
                            "logical_state": "RECEIVED",
                            "actor_type": auth.actor_type,
                            "actor_id": str(auth.actor_id),
                            "actor_role": auth.role,
                            "department_id": str(payload.department_id),
                            "doctor_id": str(payload.doctor_id),
                            "slot_id": str(payload.slot_id),
                            "reason_for_visit": payload.reason_for_visit,
                            "channel": payload.channel,
                            "planned_appointment_id": str(planned_appointment_id),
                            "planned_booking_reference": planned_booking_ref,
                            "attempt_count": 0,
                            "recovery": {"attempt_history": []},
                        },
                    )
                    self._repo.add(session, intent)
                    session.flush()
                    durable_intent_id = intent.id
                    durable_journey_id = journey.id
        except (
            HospitalNotFoundError,
            PatientNotFoundError,
            DepartmentNotFoundError,
            DoctorNotFoundError,
            InvalidInputError,
            UnauthorizedError,
        ):
            raise
        except (DatabaseIntegrityError, IntegrityError) as exc:
            constraint = _extract_constraint_name(exc)
            if "uq_action_intents_hospital_idempotency_key" in constraint:
                existing = self._replay_action_intent(
                    session_factory,
                    hospital_id=payload.hospital_id,
                    idempotency_key=idempotency_key,
                    expected_action_type="BOOK_APPOINTMENT",
                    fingerprint=fingerprint,
                )
                if existing is not None:
                    return self._load_replay_booking(
                        session_factory, existing_intent=existing
                    )
                raise IdempotencyConflictError() from exc
            raise ConcurrentBookingConflictError() from exc
        except (DatabaseError, SQLAlchemyError) as exc:
            raise DatabaseUnavailableError(
                f"Database unavailable before starting booking transaction ({sanitize_db_error(exc).split(':')[0]})."
            ) from exc

        assert durable_intent_id is not None and durable_journey_id is not None

        # TX1: Transition ActionIntent to IN_PROGRESS and execute atomic booking
        try:
            maybe_inject_fault("BEFORE_TX")
            with session_factory() as session:
                with managed_transaction(session):
                    intent = session.get(ActionIntent, durable_intent_id)
                    journey = session.get(PatientJourney, durable_journey_id)
                    assert intent is not None and journey is not None

                    payload_copy = dict(intent.payload or {})
                    payload_copy["logical_state"] = "IN_PROGRESS"
                    payload_copy["attempt_count"] = int(payload_copy.get("attempt_count", 0)) + 1
                    intent.payload = payload_copy
                    intent.execution_status = "IN_PROGRESS"

                    journey.previous_state = journey.current_state
                    journey.current_state = "COMMIT_PENDING"
                    journey.last_activity_at = utc_now()
                    session.flush()

                    maybe_inject_fault("TEMP_DB_FAILURE")

                    slot = self._repo.lock_slot_for_update(
                        session,
                        hospital_id=payload.hospital_id,
                        slot_id=payload.slot_id,
                    )
                    if slot is None:
                        raise SlotUnavailableError("Requested appointment slot does not exist.")
                    if (
                        slot.department_id != payload.department_id
                        or slot.doctor_id != payload.doctor_id
                    ):
                        raise InvalidInputError(
                            "Requested slot does not belong to the specified department and doctor."
                        )
                    if slot.status != "AVAILABLE":
                        raise SlotUnavailableError(
                            f"Appointment slot is not available (current status: {slot.status})."
                        )
                    if slot.slot_start <= utc_now():
                        raise SlotUnavailableError(
                            "Cannot book an appointment slot in the past."
                        )

                    appointment = Appointment(
                        id=planned_appointment_id,
                        hospital_id=payload.hospital_id,
                        patient_id=payload.patient_id,
                        department_id=payload.department_id,
                        doctor_id=payload.doctor_id,
                        slot_id=slot.id,
                        journey_id=journey.id,
                        booking_reference=planned_booking_ref,
                        status="CONFIRMED",
                        reason_for_visit=payload.reason_for_visit,
                        booked_at=utc_now(),
                    )
                    self._repo.add(session, appointment)
                    session.flush()

                    slot.status = "BOOKED"
                    slot.version += 1
                    slot.hold_expires_at = None

                    journey.previous_state = journey.current_state
                    journey.current_state = "VERIFIED_BOOKING"
                    journey.intent_type = "BOOK_APPOINTMENT"
                    journey.last_activity_at = utc_now()

                    intent.result_entity_type = "appointment"
                    intent.result_entity_id = appointment.id

                    self._repo.add_audit_event(
                        session,
                        AuditEvent(
                            hospital_id=payload.hospital_id,
                            journey_id=journey.id,
                            actor_type=auth.actor_type,
                            actor_id=auth.actor_id,
                            event_type="APPOINTMENT_BOOKED",
                            entity_type="appointment",
                            entity_id=appointment.id,
                            idempotency_key=idempotency_key,
                            details={
                                "booking_reference": planned_booking_ref,
                                "slot_id": str(slot.id),
                                "doctor_id": str(payload.doctor_id),
                                "department_id": str(payload.department_id),
                                "action_intent_id": str(intent.id),
                            },
                        ),
                    )
                    maybe_inject_fault("BEFORE_COMMIT")

        except (
            SlotUnavailableError,
            InvalidInputError,
            UnauthorizedError,
        ) as exc:
            self._mark_intent_final_failed(
                session_factory,
                hospital_id=payload.hospital_id,
                action_intent_id=durable_intent_id,
                error_code=exc.error_code,
                error_detail=exc.message,
            )
            raise
        except (DatabaseIntegrityError, IntegrityError) as exc:
            constraint = _extract_constraint_name(exc)
            if "uq_appointments_active_patient_doctor" in constraint:
                self._mark_intent_final_failed(
                    session_factory,
                    hospital_id=payload.hospital_id,
                    action_intent_id=durable_intent_id,
                    error_code="DUPLICATE_BOOKING",
                    error_detail="Patient already holds an active confirmed appointment with this doctor.",
                )
                raise DuplicateBookingError() from exc
            if "uq_appointments_active_slot" in constraint:
                self._mark_intent_final_failed(
                    session_factory,
                    hospital_id=payload.hospital_id,
                    action_intent_id=durable_intent_id,
                    error_code="CONCURRENT_BOOKING_CONFLICT",
                    error_detail="The slot was claimed concurrently by another request.",
                )
                raise ConcurrentBookingConflictError() from exc
            self._mark_intent_final_failed(
                session_factory,
                hospital_id=payload.hospital_id,
                action_intent_id=durable_intent_id,
                error_code="CONCURRENT_BOOKING_CONFLICT",
                error_detail="Appointment booking conflicted with a database constraint.",
            )
            raise ConcurrentBookingConflictError(
                "Appointment booking conflicted with a database constraint."
            ) from exc
        except InjectedFaultError as exc:
            task_id = self._record_uncertain_outcome(
                session_factory,
                hospital_id=payload.hospital_id,
                journey_id=durable_journey_id,
                action_intent_id=durable_intent_id,
                idempotency_key=idempotency_key,
                workflow_state="COMMIT_PENDING",
                failure_category="PROCESS_CRASH",
                error_code=exc.point,
                reason=str(exc),
            )
            raise UnknownTransactionOutcomeError(
                "Booking outcome could not be confirmed due to an interruption.",
                details={
                    "action_intent_id": str(durable_intent_id),
                    "recovery_task_id": str(task_id) if task_id else None,
                },
            ) from exc
        except (DatabaseUnavailableError, DatabaseError, SQLAlchemyError) as exc:
            task_id = self._record_uncertain_outcome(
                session_factory,
                hospital_id=payload.hospital_id,
                journey_id=durable_journey_id,
                action_intent_id=durable_intent_id,
                idempotency_key=idempotency_key,
                workflow_state="COMMIT_UNKNOWN",
                failure_category="DB_TIMEOUT",
                error_code="DATABASE_INTERRUPTION",
                reason=sanitize_db_error(exc),
            )
            raise UnknownTransactionOutcomeError(
                "Database interruption occurred during booking; recovery has been queued.",
                details={
                    "action_intent_id": str(durable_intent_id),
                    "recovery_task_id": str(task_id) if task_id else None,
                },
            ) from exc

        # TX2: Fresh-transaction read-back verification
        try:
            verified_appt = self._verify_booking_readback(
                session_factory,
                hospital_id=payload.hospital_id,
                appointment_id=planned_appointment_id,
                slot_id=payload.slot_id,
                action_intent_id=durable_intent_id,
            )
        except UnknownTransactionOutcomeError as exc:
            task_id = self._record_uncertain_outcome(
                session_factory,
                hospital_id=payload.hospital_id,
                journey_id=durable_journey_id,
                action_intent_id=durable_intent_id,
                idempotency_key=idempotency_key,
                workflow_state="COMMIT_UNKNOWN",
                failure_category="COMMIT_UNKNOWN",
                error_code="POST_COMMIT_VERIFICATION_FAILED",
                reason=exc.message,
            )
            raise UnknownTransactionOutcomeError(
                exc.message,
                details={
                    "action_intent_id": str(durable_intent_id),
                    "recovery_task_id": str(task_id) if task_id else None,
                },
            ) from exc
        except Exception as exc:
            task_id = self._record_uncertain_outcome(
                session_factory,
                hospital_id=payload.hospital_id,
                journey_id=durable_journey_id,
                action_intent_id=durable_intent_id,
                idempotency_key=idempotency_key,
                workflow_state="COMMIT_UNKNOWN",
                failure_category="COMMIT_UNKNOWN",
                error_code="POST_COMMIT_VERIFICATION_ERROR",
                reason=f"Post-commit read-back error: {type(exc).__name__}",
            )
            raise UnknownTransactionOutcomeError(
                "Booking transaction committed, but fresh read-back verification failed.",
                details={
                    "action_intent_id": str(durable_intent_id),
                    "recovery_task_id": str(task_id) if task_id else None,
                },
            ) from exc

        try:
            maybe_inject_fault("AFTER_READBACK_BEFORE_RESPONSE")
        except InjectedFaultError as exc:
            raise UnknownTransactionOutcomeError(
                "Appointment was verified in the database, but the response was interrupted before delivery. Retry with the same Idempotency-Key.",
                details={"action_intent_id": str(durable_intent_id)},
            ) from exc

        return AppointmentBookingResponse(
            verified=True,
            verification_status="VERIFIED_COMMITTED",
            idempotent_replay=False,
            action_intent_id=durable_intent_id,
            idempotency_key=idempotency_key,
            appointment=verified_appt,
        )

    def get_appointment(
        self,
        session_factory: sessionmaker[Session],
        *,
        auth: AuthContext,
        appointment_id: uuid.UUID,
    ) -> AppointmentReadResponse:
        try:
            with session_factory() as session:
                appt = self._repo.get_appointment_by_id(
                    session, appointment_id=appointment_id
                )
                if appt is None:
                    raise AppointmentNotFoundError()

                auth.require_patient_scope(
                    target_hospital_id=appt.hospital_id,
                    target_patient_id=appt.patient_id,
                    staff_permission="appointments:read",
                    self_permission="appointments:read:self",
                )

                bundle = self._repo.get_appointment_bundle(
                    session,
                    hospital_id=appt.hospital_id,
                    appointment_id=appt.id,
                )
                if bundle is None:
                    raise AppointmentNotFoundError()
                return _to_appointment_read_response(bundle)
        except (AppointmentNotFoundError, UnauthorizedError):
            raise
        except SQLAlchemyError as exc:
            raise DatabaseUnavailableError(
                f"Unable to retrieve appointment ({sanitize_db_error(exc).split(':')[0]})."
            ) from exc

    def _load_replay_reschedule(
        self,
        session_factory: sessionmaker[Session],
        *,
        existing_intent: ActionIntent,
    ) -> AppointmentRescheduleResponse:
        if existing_intent.result_entity_id is None:
            raise UnknownTransactionOutcomeError(
                details={"action_intent_id": str(existing_intent.id)}
            )
        with session_factory() as session:
            bundle = self._repo.get_appointment_bundle(
                session,
                hospital_id=existing_intent.hospital_id,
                appointment_id=existing_intent.result_entity_id,
            )
            if bundle is None:
                raise UnknownTransactionOutcomeError(
                    details={"action_intent_id": str(existing_intent.id)}
                )
            new_appt = bundle[0]
            prev_id = new_appt.rescheduled_from_appointment_id
            prev_slot_raw = existing_intent.payload.get("old_slot_id")
            if prev_id is None or not prev_slot_raw:
                raise UnknownTransactionOutcomeError(
                    details={"action_intent_id": str(existing_intent.id)}
                )
            return AppointmentRescheduleResponse(
                verified=True,
                verification_status="VERIFIED_COMMITTED",
                idempotent_replay=True,
                action_intent_id=existing_intent.id,
                idempotency_key=existing_intent.idempotency_key,
                previous_appointment_id=prev_id,
                previous_status="RESCHEDULED",
                released_slot_id=uuid.UUID(str(prev_slot_raw)),
                appointment=_to_appointment_read_response(bundle),
            )

    def reschedule_appointment(
        self,
        session_factory: sessionmaker[Session],
        *,
        auth: AuthContext,
        appointment_id: uuid.UUID,
        payload: AppointmentRescheduleRequest,
        idempotency_key: str,
    ) -> AppointmentRescheduleResponse:
        fingerprint = compute_request_fingerprint(
            "RESCHEDULE_APPOINTMENT",
            {
                "hospital_id": auth.hospital_id,
                "appointment_id": appointment_id,
                "new_slot_id": payload.new_slot_id,
                "reason": payload.reason,
            },
        )

        try:
            existing = self._replay_action_intent(
                session_factory,
                hospital_id=auth.hospital_id,
                idempotency_key=idempotency_key,
                expected_action_type="RESCHEDULE_APPOINTMENT",
                fingerprint=fingerprint,
            )
            if existing is not None:
                return self._load_replay_reschedule(
                    session_factory, existing_intent=existing
                )
        except (
            IdempotencyConflictError,
            UnknownTransactionOutcomeError,
            AppointmentStateError,
            SlotUnavailableError,
            DuplicateBookingError,
            ConcurrentBookingConflictError,
        ):
            raise
        except SQLAlchemyError as exc:
            raise DatabaseUnavailableError(
                f"Database unavailable while checking reschedule idempotency ({sanitize_db_error(exc).split(':')[0]})."
            ) from exc

        planned_new_appointment_id = uuid.uuid4()
        planned_new_booking_ref = f"CL-{uuid.uuid4().hex[:8].upper()}"
        durable_intent_id: uuid.UUID | None = None
        durable_journey_id: uuid.UUID | None = None
        old_slot_id: uuid.UUID | None = None

        # TX0: Validate appointment ownership & persist durable ActionIntent
        try:
            with session_factory() as session:
                with managed_transaction(session):
                    old_appt = self._repo.get_appointment_by_id(
                        session, appointment_id=appointment_id
                    )
                    if old_appt is None:
                        raise AppointmentNotFoundError()

                    auth.require_patient_scope(
                        target_hospital_id=old_appt.hospital_id,
                        target_patient_id=old_appt.patient_id,
                        staff_permission="appointments:reschedule",
                        self_permission="appointments:reschedule:self",
                    )

                    if old_appt.status != "CONFIRMED":
                        raise AppointmentStateError(
                            f"Only CONFIRMED appointments can be rescheduled (current status: {old_appt.status})."
                        )
                    if payload.new_slot_id == old_appt.slot_id:
                        raise InvalidInputError(
                            "new_slot_id must be different from the current appointment slot."
                        )

                    old_slot_id = old_appt.slot_id
                    journey_id = old_appt.journey_id
                    if journey_id is None:
                        journey = PatientJourney(
                            hospital_id=old_appt.hospital_id,
                            patient_id=old_appt.patient_id,
                            channel="DESK" if auth.actor_type == "STAFF" else "WEB",
                            current_state="INTENT_CAPTURED",
                            intent_type="RESCHEDULE_APPOINTMENT",
                        )
                        self._repo.add(session, journey)
                        session.flush()
                        journey_id = journey.id

                    intent = ActionIntent(
                        hospital_id=old_appt.hospital_id,
                        journey_id=journey_id,
                        patient_id=old_appt.patient_id,
                        action_type="RESCHEDULE_APPOINTMENT",
                        idempotency_key=idempotency_key,
                        request_fingerprint=fingerprint,
                        execution_status="PENDING",
                        payload={
                            "logical_state": "RECEIVED",
                            "actor_type": auth.actor_type,
                            "actor_id": str(auth.actor_id),
                            "actor_role": auth.role,
                            "old_appointment_id": str(old_appt.id),
                            "old_slot_id": str(old_appt.slot_id),
                            "new_slot_id": str(payload.new_slot_id),
                            "reason": payload.reason,
                            "planned_new_appointment_id": str(planned_new_appointment_id),
                            "planned_new_booking_reference": planned_new_booking_ref,
                            "attempt_count": 0,
                            "recovery": {"attempt_history": []},
                        },
                    )
                    self._repo.add(session, intent)
                    session.flush()
                    durable_intent_id = intent.id
                    durable_journey_id = journey_id
        except (
            AppointmentNotFoundError,
            AppointmentStateError,
            InvalidInputError,
            UnauthorizedError,
        ):
            raise
        except (DatabaseIntegrityError, IntegrityError) as exc:
            constraint = _extract_constraint_name(exc)
            if "uq_action_intents_hospital_idempotency_key" in constraint:
                existing = self._replay_action_intent(
                    session_factory,
                    hospital_id=auth.hospital_id,
                    idempotency_key=idempotency_key,
                    expected_action_type="RESCHEDULE_APPOINTMENT",
                    fingerprint=fingerprint,
                )
                if existing is not None:
                    return self._load_replay_reschedule(
                        session_factory, existing_intent=existing
                    )
                raise IdempotencyConflictError() from exc
            raise ConcurrentBookingConflictError() from exc
        except (DatabaseError, SQLAlchemyError) as exc:
            raise DatabaseUnavailableError(
                f"Database unavailable before rescheduling ({sanitize_db_error(exc).split(':')[0]})."
            ) from exc

        assert (
            durable_intent_id is not None
            and durable_journey_id is not None
            and old_slot_id is not None
        )

        # TX1: Atomic swap with deterministic lock ordering
        try:
            maybe_inject_fault("BEFORE_TX")
            with session_factory() as session:
                with managed_transaction(session):
                    intent = session.get(ActionIntent, durable_intent_id)
                    journey = session.get(PatientJourney, durable_journey_id)
                    assert intent is not None and journey is not None

                    payload_copy = dict(intent.payload or {})
                    payload_copy["logical_state"] = "IN_PROGRESS"
                    payload_copy["attempt_count"] = int(payload_copy.get("attempt_count", 0)) + 1
                    intent.payload = payload_copy
                    intent.execution_status = "IN_PROGRESS"

                    journey.previous_state = journey.current_state
                    journey.current_state = "COMMIT_PENDING"
                    journey.last_activity_at = utc_now()
                    session.flush()

                    maybe_inject_fault("TEMP_DB_FAILURE")

                    old_appt = self._repo.lock_appointment_for_update(
                        session, appointment_id=appointment_id
                    )
                    if old_appt is None:
                        raise AppointmentNotFoundError()
                    if old_appt.status != "CONFIRMED":
                        raise AppointmentStateError(
                            f"Only CONFIRMED appointments can be rescheduled (current status: {old_appt.status})."
                        )

                    locked_slots = self._repo.lock_slots_ordered_for_update(
                        session,
                        hospital_id=old_appt.hospital_id,
                        slot_ids=[old_appt.slot_id, payload.new_slot_id],
                    )
                    old_slot = locked_slots.get(old_appt.slot_id)
                    new_slot = locked_slots.get(payload.new_slot_id)
                    if old_slot is None or new_slot is None:
                        raise SlotUnavailableError(
                            "Requested replacement slot was not found in this hospital."
                        )
                    if new_slot.status != "AVAILABLE":
                        raise SlotUnavailableError(
                            f"Replacement slot is not available (current status: {new_slot.status})."
                        )
                    if new_slot.slot_start <= utc_now():
                        raise SlotUnavailableError(
                            "Cannot reschedule to an appointment slot in the past."
                        )
                    if (
                        self._repo.get_active_department(
                            session,
                            hospital_id=old_appt.hospital_id,
                            department_id=new_slot.department_id,
                        )
                        is None
                    ):
                        raise DepartmentNotFoundError()
                    if (
                        self._repo.get_active_doctor(
                            session,
                            hospital_id=old_appt.hospital_id,
                            department_id=new_slot.department_id,
                            doctor_id=new_slot.doctor_id,
                        )
                        is None
                    ):
                        raise DoctorNotFoundError()

                    old_appt.status = "RESCHEDULED"
                    session.flush()

                    if old_slot.status == "BOOKED":
                        old_slot.status = "AVAILABLE"
                        old_slot.version += 1

                    new_slot.status = "BOOKED"
                    new_slot.version += 1
                    new_slot.hold_expires_at = None

                    new_appt = Appointment(
                        id=planned_new_appointment_id,
                        hospital_id=old_appt.hospital_id,
                        patient_id=old_appt.patient_id,
                        department_id=new_slot.department_id,
                        doctor_id=new_slot.doctor_id,
                        slot_id=new_slot.id,
                        journey_id=durable_journey_id,
                        rescheduled_from_appointment_id=old_appt.id,
                        booking_reference=planned_new_booking_ref,
                        status="CONFIRMED",
                        reason_for_visit=payload.reason or old_appt.reason_for_visit,
                        booked_at=utc_now(),
                    )
                    self._repo.add(session, new_appt)
                    session.flush()

                    journey.previous_state = journey.current_state
                    journey.current_state = "RESCHEDULED"
                    journey.intent_type = "RESCHEDULE_APPOINTMENT"
                    journey.last_activity_at = utc_now()

                    intent.result_entity_type = "appointment"
                    intent.result_entity_id = new_appt.id

                    self._repo.add_audit_event(
                        session,
                        AuditEvent(
                            hospital_id=old_appt.hospital_id,
                            journey_id=durable_journey_id,
                            actor_type=auth.actor_type,
                            actor_id=auth.actor_id,
                            event_type="APPOINTMENT_RESCHEDULED",
                            entity_type="appointment",
                            entity_id=new_appt.id,
                            idempotency_key=idempotency_key,
                            details={
                                "previous_appointment_id": str(old_appt.id),
                                "released_slot_id": str(old_slot.id),
                                "new_slot_id": str(new_slot.id),
                                "new_booking_reference": planned_new_booking_ref,
                                "action_intent_id": str(intent.id),
                            },
                        ),
                    )
                    maybe_inject_fault("BEFORE_COMMIT")

        except (
            AppointmentNotFoundError,
            AppointmentStateError,
            DepartmentNotFoundError,
            DoctorNotFoundError,
            InvalidInputError,
            SlotUnavailableError,
            UnauthorizedError,
        ) as exc:
            self._mark_intent_final_failed(
                session_factory,
                hospital_id=auth.hospital_id,
                action_intent_id=durable_intent_id,
                error_code=exc.error_code,
                error_detail=exc.message,
            )
            raise
        except (DatabaseIntegrityError, IntegrityError) as exc:
            constraint = _extract_constraint_name(exc)
            if "uq_appointments_active_patient_doctor" in constraint:
                self._mark_intent_final_failed(
                    session_factory,
                    hospital_id=auth.hospital_id,
                    action_intent_id=durable_intent_id,
                    error_code="DUPLICATE_BOOKING",
                    error_detail="Patient already holds an active confirmed appointment with this doctor.",
                )
                raise DuplicateBookingError() from exc
            self._mark_intent_final_failed(
                session_factory,
                hospital_id=auth.hospital_id,
                action_intent_id=durable_intent_id,
                error_code="CONCURRENT_BOOKING_CONFLICT",
                error_detail="Appointment rescheduling conflicted with a database constraint.",
            )
            raise ConcurrentBookingConflictError(
                "Appointment rescheduling conflicted with a database constraint."
            ) from exc
        except InjectedFaultError as exc:
            task_id = self._record_uncertain_outcome(
                session_factory,
                hospital_id=auth.hospital_id,
                journey_id=durable_journey_id,
                action_intent_id=durable_intent_id,
                idempotency_key=idempotency_key,
                workflow_state="COMMIT_PENDING",
                failure_category="PROCESS_CRASH",
                error_code=exc.point,
                reason=str(exc),
            )
            raise UnknownTransactionOutcomeError(
                "Rescheduling outcome could not be confirmed due to an interruption.",
                details={
                    "action_intent_id": str(durable_intent_id),
                    "recovery_task_id": str(task_id) if task_id else None,
                },
            ) from exc
        except (DatabaseUnavailableError, DatabaseError, SQLAlchemyError) as exc:
            task_id = self._record_uncertain_outcome(
                session_factory,
                hospital_id=auth.hospital_id,
                journey_id=durable_journey_id,
                action_intent_id=durable_intent_id,
                idempotency_key=idempotency_key,
                workflow_state="COMMIT_UNKNOWN",
                failure_category="DB_TIMEOUT",
                error_code="DATABASE_INTERRUPTION",
                reason=sanitize_db_error(exc),
            )
            raise UnknownTransactionOutcomeError(
                "Database interruption occurred during rescheduling; recovery has been queued.",
                details={
                    "action_intent_id": str(durable_intent_id),
                    "recovery_task_id": str(task_id) if task_id else None,
                },
            ) from exc

        # TX2: Fresh-transaction read-back verification
        try:
            verified_appt = self._verify_reschedule_readback(
                session_factory,
                hospital_id=auth.hospital_id,
                old_appointment_id=appointment_id,
                old_slot_id=old_slot_id,
                new_appointment_id=planned_new_appointment_id,
                new_slot_id=payload.new_slot_id,
                action_intent_id=durable_intent_id,
            )
        except UnknownTransactionOutcomeError as exc:
            task_id = self._record_uncertain_outcome(
                session_factory,
                hospital_id=auth.hospital_id,
                journey_id=durable_journey_id,
                action_intent_id=durable_intent_id,
                idempotency_key=idempotency_key,
                workflow_state="COMMIT_UNKNOWN",
                failure_category="COMMIT_UNKNOWN",
                error_code="POST_COMMIT_VERIFICATION_FAILED",
                reason=exc.message,
            )
            raise UnknownTransactionOutcomeError(
                exc.message,
                details={
                    "action_intent_id": str(durable_intent_id),
                    "recovery_task_id": str(task_id) if task_id else None,
                },
            ) from exc
        except Exception as exc:
            task_id = self._record_uncertain_outcome(
                session_factory,
                hospital_id=auth.hospital_id,
                journey_id=durable_journey_id,
                action_intent_id=durable_intent_id,
                idempotency_key=idempotency_key,
                workflow_state="COMMIT_UNKNOWN",
                failure_category="COMMIT_UNKNOWN",
                error_code="POST_COMMIT_VERIFICATION_ERROR",
                reason=f"Reschedule read-back error: {type(exc).__name__}",
            )
            raise UnknownTransactionOutcomeError(
                "Reschedule committed, but fresh read-back verification failed.",
                details={
                    "action_intent_id": str(durable_intent_id),
                    "recovery_task_id": str(task_id) if task_id else None,
                },
            ) from exc

        try:
            maybe_inject_fault("AFTER_READBACK_BEFORE_RESPONSE")
        except InjectedFaultError as exc:
            raise UnknownTransactionOutcomeError(
                "Reschedule was verified in the database, but the response was interrupted before delivery. Retry with the same Idempotency-Key.",
                details={"action_intent_id": str(durable_intent_id)},
            ) from exc

        return AppointmentRescheduleResponse(
            verified=True,
            verification_status="VERIFIED_COMMITTED",
            idempotent_replay=False,
            action_intent_id=durable_intent_id,
            idempotency_key=idempotency_key,
            previous_appointment_id=appointment_id,
            previous_status="RESCHEDULED",
            released_slot_id=old_slot_id,
            appointment=verified_appt,
        )

    def _load_replay_cancel(
        self,
        session_factory: sessionmaker[Session],
        *,
        existing_intent: ActionIntent,
    ) -> AppointmentCancelResponse:
        if existing_intent.result_entity_id is None:
            raise UnknownTransactionOutcomeError(
                details={"action_intent_id": str(existing_intent.id)}
            )
        with session_factory() as session:
            bundle = self._repo.get_appointment_bundle(
                session,
                hospital_id=existing_intent.hospital_id,
                appointment_id=existing_intent.result_entity_id,
            )
            if bundle is None:
                raise UnknownTransactionOutcomeError(
                    details={"action_intent_id": str(existing_intent.id)}
                )
            return AppointmentCancelResponse(
                verified=True,
                verification_status="VERIFIED_COMMITTED",
                idempotent_replay=True,
                action_intent_id=existing_intent.id,
                idempotency_key=existing_intent.idempotency_key,
                released_slot_id=bundle[4].id,
                appointment=_to_appointment_read_response(bundle),
            )

    def cancel_appointment(
        self,
        session_factory: sessionmaker[Session],
        *,
        auth: AuthContext,
        appointment_id: uuid.UUID,
        payload: AppointmentCancelRequest,
        idempotency_key: str,
    ) -> AppointmentCancelResponse:
        fingerprint = compute_request_fingerprint(
            "CANCEL_APPOINTMENT",
            {
                "hospital_id": auth.hospital_id,
                "appointment_id": appointment_id,
                "cancellation_reason": payload.cancellation_reason,
            },
        )

        try:
            existing = self._replay_action_intent(
                session_factory,
                hospital_id=auth.hospital_id,
                idempotency_key=idempotency_key,
                expected_action_type="CANCEL_APPOINTMENT",
                fingerprint=fingerprint,
            )
            if existing is not None:
                return self._load_replay_cancel(
                    session_factory, existing_intent=existing
                )
        except (
            IdempotencyConflictError,
            UnknownTransactionOutcomeError,
            AppointmentStateError,
            SlotUnavailableError,
        ):
            raise
        except SQLAlchemyError as exc:
            raise DatabaseUnavailableError(
                f"Database unavailable while checking cancellation idempotency ({sanitize_db_error(exc).split(':')[0]})."
            ) from exc

        durable_intent_id: uuid.UUID | None = None
        durable_journey_id: uuid.UUID | None = None
        slot_id: uuid.UUID | None = None

        # TX0: Validate ownership & persist durable ActionIntent
        try:
            with session_factory() as session:
                with managed_transaction(session):
                    appt = self._repo.get_appointment_by_id(
                        session, appointment_id=appointment_id
                    )
                    if appt is None:
                        raise AppointmentNotFoundError()

                    auth.require_patient_scope(
                        target_hospital_id=appt.hospital_id,
                        target_patient_id=appt.patient_id,
                        staff_permission="appointments:cancel",
                        self_permission="appointments:cancel:self",
                    )

                    if appt.status != "CONFIRMED":
                        raise AppointmentStateError(
                            f"Only CONFIRMED appointments can be cancelled (current status: {appt.status})."
                        )

                    slot_id = appt.slot_id
                    journey_id = appt.journey_id
                    if journey_id is None:
                        journey = PatientJourney(
                            hospital_id=appt.hospital_id,
                            patient_id=appt.patient_id,
                            channel="DESK" if auth.actor_type == "STAFF" else "WEB",
                            current_state="INTENT_CAPTURED",
                            intent_type="CANCEL_APPOINTMENT",
                        )
                        self._repo.add(session, journey)
                        session.flush()
                        journey_id = journey.id

                    intent = ActionIntent(
                        hospital_id=appt.hospital_id,
                        journey_id=journey_id,
                        patient_id=appt.patient_id,
                        action_type="CANCEL_APPOINTMENT",
                        idempotency_key=idempotency_key,
                        request_fingerprint=fingerprint,
                        execution_status="PENDING",
                        payload={
                            "logical_state": "RECEIVED",
                            "actor_type": auth.actor_type,
                            "actor_id": str(auth.actor_id),
                            "actor_role": auth.role,
                            "appointment_id": str(appt.id),
                            "slot_id": str(appt.slot_id),
                            "cancellation_reason": payload.cancellation_reason,
                            "attempt_count": 0,
                            "recovery": {"attempt_history": []},
                        },
                    )
                    self._repo.add(session, intent)
                    session.flush()
                    durable_intent_id = intent.id
                    durable_journey_id = journey_id
        except (
            AppointmentNotFoundError,
            AppointmentStateError,
            UnauthorizedError,
        ):
            raise
        except (DatabaseIntegrityError, IntegrityError) as exc:
            constraint = _extract_constraint_name(exc)
            if "uq_action_intents_hospital_idempotency_key" in constraint:
                existing = self._replay_action_intent(
                    session_factory,
                    hospital_id=auth.hospital_id,
                    idempotency_key=idempotency_key,
                    expected_action_type="CANCEL_APPOINTMENT",
                    fingerprint=fingerprint,
                )
                if existing is not None:
                    return self._load_replay_cancel(
                        session_factory, existing_intent=existing
                    )
                raise IdempotencyConflictError() from exc
            raise ConcurrentBookingConflictError() from exc
        except (DatabaseError, SQLAlchemyError) as exc:
            raise DatabaseUnavailableError(
                f"Database unavailable before cancellation ({sanitize_db_error(exc).split(':')[0]})."
            ) from exc

        assert (
            durable_intent_id is not None
            and durable_journey_id is not None
            and slot_id is not None
        )

        # TX1: Atomic cancellation + slot release
        try:
            maybe_inject_fault("BEFORE_TX")
            with session_factory() as session:
                with managed_transaction(session):
                    intent = session.get(ActionIntent, durable_intent_id)
                    journey = session.get(PatientJourney, durable_journey_id)
                    assert intent is not None and journey is not None

                    payload_copy = dict(intent.payload or {})
                    payload_copy["logical_state"] = "IN_PROGRESS"
                    payload_copy["attempt_count"] = int(payload_copy.get("attempt_count", 0)) + 1
                    intent.payload = payload_copy
                    intent.execution_status = "IN_PROGRESS"

                    journey.previous_state = journey.current_state
                    journey.current_state = "COMMIT_PENDING"
                    journey.last_activity_at = utc_now()
                    session.flush()

                    maybe_inject_fault("TEMP_DB_FAILURE")

                    appt = self._repo.lock_appointment_for_update(
                        session, appointment_id=appointment_id
                    )
                    if appt is None:
                        raise AppointmentNotFoundError()
                    if appt.status != "CONFIRMED":
                        raise AppointmentStateError(
                            f"Only CONFIRMED appointments can be cancelled (current status: {appt.status})."
                        )

                    slot = self._repo.lock_slot_for_update(
                        session,
                        hospital_id=appt.hospital_id,
                        slot_id=appt.slot_id,
                    )
                    if slot is None:
                        raise SlotUnavailableError("Associated appointment slot not found.")

                    now = utc_now()
                    appt.status = "CANCELLED"
                    appt.cancelled_at = now
                    appt.cancellation_reason = (
                        payload.cancellation_reason or "Cancelled by authorized request"
                    )
                    appt.cancelled_by_type = auth.actor_type
                    appt.cancelled_by_id = auth.actor_id

                    if slot.status == "BOOKED":
                        slot.status = "AVAILABLE"
                        slot.version += 1

                    journey.previous_state = journey.current_state
                    journey.current_state = "CANCELLED"
                    journey.intent_type = "CANCEL_APPOINTMENT"
                    journey.last_activity_at = now

                    intent.result_entity_type = "appointment"
                    intent.result_entity_id = appt.id

                    self._repo.add_audit_event(
                        session,
                        AuditEvent(
                            hospital_id=appt.hospital_id,
                            journey_id=durable_journey_id,
                            actor_type=auth.actor_type,
                            actor_id=auth.actor_id,
                            event_type="APPOINTMENT_CANCELLED",
                            entity_type="appointment",
                            entity_id=appt.id,
                            idempotency_key=idempotency_key,
                            details={
                                "booking_reference": appt.booking_reference,
                                "released_slot_id": str(slot.id),
                                "cancelled_by_type": auth.actor_type,
                                "action_intent_id": str(intent.id),
                            },
                        ),
                    )
                    maybe_inject_fault("BEFORE_COMMIT")

        except (
            AppointmentNotFoundError,
            AppointmentStateError,
            SlotUnavailableError,
            UnauthorizedError,
        ) as exc:
            self._mark_intent_final_failed(
                session_factory,
                hospital_id=auth.hospital_id,
                action_intent_id=durable_intent_id,
                error_code=exc.error_code,
                error_detail=exc.message,
            )
            raise
        except (DatabaseIntegrityError, IntegrityError) as exc:
            self._mark_intent_final_failed(
                session_factory,
                hospital_id=auth.hospital_id,
                action_intent_id=durable_intent_id,
                error_code="DATABASE_CONSTRAINT_ERROR",
                error_detail="Database constraint prevented appointment cancellation.",
            )
            raise DatabaseUnavailableError(
                "Database constraint prevented appointment cancellation."
            ) from exc
        except InjectedFaultError as exc:
            task_id = self._record_uncertain_outcome(
                session_factory,
                hospital_id=auth.hospital_id,
                journey_id=durable_journey_id,
                action_intent_id=durable_intent_id,
                idempotency_key=idempotency_key,
                workflow_state="COMMIT_PENDING",
                failure_category="PROCESS_CRASH",
                error_code=exc.point,
                reason=str(exc),
            )
            raise UnknownTransactionOutcomeError(
                "Cancellation outcome could not be confirmed due to an interruption.",
                details={
                    "action_intent_id": str(durable_intent_id),
                    "recovery_task_id": str(task_id) if task_id else None,
                },
            ) from exc
        except (DatabaseUnavailableError, DatabaseError, SQLAlchemyError) as exc:
            task_id = self._record_uncertain_outcome(
                session_factory,
                hospital_id=auth.hospital_id,
                journey_id=durable_journey_id,
                action_intent_id=durable_intent_id,
                idempotency_key=idempotency_key,
                workflow_state="COMMIT_UNKNOWN",
                failure_category="DB_TIMEOUT",
                error_code="DATABASE_INTERRUPTION",
                reason=sanitize_db_error(exc),
            )
            raise UnknownTransactionOutcomeError(
                "Database interruption occurred during cancellation; recovery has been queued.",
                details={
                    "action_intent_id": str(durable_intent_id),
                    "recovery_task_id": str(task_id) if task_id else None,
                },
            ) from exc

        # TX2: Fresh-transaction read-back verification
        try:
            verified_appt = self._verify_cancel_readback(
                session_factory,
                hospital_id=auth.hospital_id,
                appointment_id=appointment_id,
                slot_id=slot_id,
                action_intent_id=durable_intent_id,
            )
        except UnknownTransactionOutcomeError as exc:
            task_id = self._record_uncertain_outcome(
                session_factory,
                hospital_id=auth.hospital_id,
                journey_id=durable_journey_id,
                action_intent_id=durable_intent_id,
                idempotency_key=idempotency_key,
                workflow_state="COMMIT_UNKNOWN",
                failure_category="COMMIT_UNKNOWN",
                error_code="POST_COMMIT_VERIFICATION_FAILED",
                reason=exc.message,
            )
            raise UnknownTransactionOutcomeError(
                exc.message,
                details={
                    "action_intent_id": str(durable_intent_id),
                    "recovery_task_id": str(task_id) if task_id else None,
                },
            ) from exc
        except Exception as exc:
            task_id = self._record_uncertain_outcome(
                session_factory,
                hospital_id=auth.hospital_id,
                journey_id=durable_journey_id,
                action_intent_id=durable_intent_id,
                idempotency_key=idempotency_key,
                workflow_state="COMMIT_UNKNOWN",
                failure_category="COMMIT_UNKNOWN",
                error_code="POST_COMMIT_VERIFICATION_ERROR",
                reason=f"Cancellation read-back error: {type(exc).__name__}",
            )
            raise UnknownTransactionOutcomeError(
                "Cancellation committed, but fresh read-back verification failed.",
                details={
                    "action_intent_id": str(durable_intent_id),
                    "recovery_task_id": str(task_id) if task_id else None,
                },
            ) from exc

        try:
            maybe_inject_fault("AFTER_READBACK_BEFORE_RESPONSE")
        except InjectedFaultError as exc:
            raise UnknownTransactionOutcomeError(
                "Cancellation was verified in the database, but the response was interrupted before delivery. Retry with the same Idempotency-Key.",
                details={"action_intent_id": str(durable_intent_id)},
            ) from exc

        return AppointmentCancelResponse(
            verified=True,
            verification_status="VERIFIED_COMMITTED",
            idempotent_replay=False,
            action_intent_id=durable_intent_id,
            idempotency_key=idempotency_key,
            released_slot_id=slot_id,
            appointment=verified_appt,
        )
