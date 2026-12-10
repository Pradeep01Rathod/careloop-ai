"""Evidence-based reconciliation engine, recovery worker coordinator, and handoff foundation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import random
from typing import Any
import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.auth import AuthContext
from app.core.config import Settings, get_settings
from app.core.exceptions import (
    ActionNotFoundError,
    DatabaseUnavailableError,
    JourneyNotFoundError,
    RecoveryStateError,
    RecoveryTaskNotFoundError,
)
from app.core.fault_injection import (
    InjectedLeaseExpirationError,
    InjectedPermanentRecoveryError,
    InjectedFaultError,
    maybe_inject_fault,
)
from app.db.base import utc_now
from app.db.exceptions import DatabaseError, DatabaseIntegrityError, sanitize_db_error
from app.db.session import (
    clear_active_tenant_context,
    managed_transaction,
    set_active_worker_context,
)
from app.models import (
    ActionIntent,
    Appointment,
    AppointmentSlot,
    AuditEvent,
    HandoffTask,
    Hospital,
    PatientJourney,
    RecoveryTask,
)
from app.repositories.appointment_repository import AppointmentRepository
from app.repositories.recovery_repository import RecoveryRepository
from app.schemas.recovery import (
    ActionIntentResponse,
    HandoffTaskSummary,
    PatientJourneyResponse,
    RecoveryRetryResponse,
    RecoveryTaskListResponse,
    RecoveryTaskSummary,
)


@dataclass(frozen=True)
class ClaimedRecoveryTask:
    """In-memory handle for a PostgreSQL-claimed recovery task lease."""

    task_id: uuid.UUID
    hospital_id: uuid.UUID
    journey_id: uuid.UUID
    action_intent_id: uuid.UUID | None
    idempotency_key: str
    claimed_attempt: int
    max_retries: int
    worker_id: str
    lease_token: str
    was_expired_lease: bool


def compute_backoff_seconds(
    attempt: int,
    *,
    base_seconds: float,
    max_seconds: float,
    rng: random.Random | None = None,
) -> float:
    """Compute bounded exponential backoff with positive jitter."""
    exp = min(max_seconds, base_seconds * (2 ** max(0, attempt - 1)))
    generator = rng or random
    jitter = generator.uniform(0.0, 0.25 * exp)
    return min(max_seconds, round(exp + jitter, 3))


def _to_handoff_summary(h: HandoffTask) -> HandoffTaskSummary:
    return HandoffTaskSummary(
        id=h.id,
        hospital_id=h.hospital_id,
        journey_id=h.journey_id,
        patient_id=h.patient_id,
        escalation_reason=h.escalation_reason,
        summary=h.summary,
        priority=h.priority,
        queue_name=h.queue_name,
        assigned_staff_id=h.assigned_staff_id,
        assigned_at=h.assigned_at,
        acknowledged_at=h.acknowledged_at,
        resolution_status=h.resolution_status,
        escalation_deadline=h.escalation_deadline,
        resolved_at=h.resolved_at,
    )


def _to_recovery_summary(
    task: RecoveryTask,
    intent: ActionIntent | None = None,
) -> RecoveryTaskSummary:
    payload = (intent.payload or {}) if intent is not None else {}
    rec_meta = payload.get("recovery") if isinstance(payload, dict) else {}
    if not isinstance(rec_meta, dict):
        rec_meta = {}
    history = rec_meta.get("attempt_history", [])
    if not isinstance(history, list):
        history = []

    lease_expires = (
        task.next_retry_at if task.resolution_status == "IN_PROGRESS" else None
    )
    return RecoveryTaskSummary(
        id=task.id,
        hospital_id=task.hospital_id,
        journey_id=task.journey_id,
        action_intent_id=task.action_intent_id,
        workflow_state=task.workflow_state,
        action_execution_status=task.action_execution_status,
        idempotency_key=task.idempotency_key,
        retry_count=task.retry_count,
        max_retries=task.max_retries,
        failure_category=task.failure_category,
        next_retry_at=task.next_retry_at,
        lease_expires_at=lease_expires,
        worker_id=rec_meta.get("active_worker_id"),
        resolution_status=task.resolution_status,
        last_error=task.last_error,
        last_attempted_at=task.last_attempted_at,
        resolved_at=task.resolved_at,
        created_at=task.created_at,
        updated_at=task.updated_at,
        attempt_history=history,
    )


def _to_action_response(
    intent: ActionIntent,
    *,
    task: RecoveryTask | None = None,
    handoff: HandoffTask | None = None,
) -> ActionIntentResponse:
    payload = intent.payload or {}
    logical_state = str(payload.get("logical_state") or intent.execution_status)
    attempt_count = int(payload.get("attempt_count") or 0)
    return ActionIntentResponse(
        id=intent.id,
        hospital_id=intent.hospital_id,
        journey_id=intent.journey_id,
        patient_id=intent.patient_id,
        action_type=intent.action_type,
        idempotency_key=intent.idempotency_key,
        request_fingerprint=intent.request_fingerprint,
        execution_status=intent.execution_status,
        logical_state=logical_state,
        attempt_count=attempt_count,
        result_entity_type=intent.result_entity_type,
        result_entity_id=intent.result_entity_id,
        verified_at=intent.verified_at,
        error_code=intent.error_code,
        error_detail=intent.error_detail,
        created_at=intent.created_at,
        updated_at=intent.updated_at,
        recovery_task=_to_recovery_summary(task, intent) if task else None,
        handoff_task=_to_handoff_summary(handoff) if handoff else None,
    )


class RecoveryService:
    """Durable recovery ledger, worker coordination, and evidence reconciliation."""

    def __init__(
        self,
        repo: RecoveryRepository | None = None,
        appt_repo: AppointmentRepository | None = None,
    ) -> None:
        self._repo = repo or RecoveryRepository()
        self._appt_repo = appt_repo or AppointmentRepository()

    def discover_abandoned_actions(
        self,
        session_factory: sessionmaker[Session],
        *,
        hospital_id: uuid.UUID | None = None,
        abandoned_threshold_seconds: int | None = None,
        limit: int = 25,
    ) -> int:
        """Discover stale PENDING/IN_PROGRESS/COMMIT_UNKNOWN intents lacking recovery tasks."""
        settings = get_settings()
        threshold = (
            abandoned_threshold_seconds
            if abandoned_threshold_seconds is not None
            else settings.recovery_abandoned_threshold_seconds
        )
        now = utc_now()
        cutoff = now - timedelta(seconds=threshold)
        created_count = 0

        with session_factory() as session:
            with managed_transaction(session):
                abandoned = self._repo.find_abandoned_action_intents(
                    session, cutoff_time=cutoff, hospital_id=hospital_id, limit=limit
                )
                for intent in abandoned:
                    existing_before = self._repo.get_recovery_task_by_key(
                        session,
                        hospital_id=intent.hospital_id,
                        idempotency_key=intent.idempotency_key,
                    )
                    if existing_before is not None:
                        continue
                    category = (
                        "COMMIT_UNKNOWN"
                        if intent.execution_status == "COMMIT_UNKNOWN"
                        else "PROCESS_CRASH"
                    )
                    task = self._repo.upsert_recovery_task(
                        session,
                        hospital_id=intent.hospital_id,
                        journey_id=intent.journey_id,
                        action_intent_id=intent.id,
                        workflow_state="COMMIT_UNKNOWN",
                        action_execution_status=intent.execution_status,
                        idempotency_key=intent.idempotency_key,
                        max_retries=settings.recovery_max_retries,
                        failure_category=category,
                        next_retry_at=now,
                        last_error=(
                            f"Abandoned {intent.execution_status} action discovered by reconciler."
                        ),
                    )
                    self._repo.add_audit_event(
                        session,
                        AuditEvent(
                            hospital_id=intent.hospital_id,
                            journey_id=intent.journey_id,
                            actor_type="RECOVERY_WORKER",
                            actor_id=None,
                            event_type="ABANDONED_ACTION_DISCOVERED",
                            entity_type="recovery_task",
                            entity_id=task.id,
                            idempotency_key=intent.idempotency_key,
                            details={
                                "action_intent_id": str(intent.id),
                                "execution_status": intent.execution_status,
                            },
                        ),
                    )
                    created_count += 1
        return created_count

    def claim_due_tasks(
        self,
        session_factory: sessionmaker[Session],
        *,
        worker_id: str,
        hospital_id: uuid.UUID | None = None,
        batch_size: int | None = None,
        lease_seconds: int | None = None,
    ) -> list[ClaimedRecoveryTask]:
        """Atomically claim due PENDING or expired-lease tasks via SKIP LOCKED."""
        settings = get_settings()
        eff_batch = batch_size or settings.recovery_worker_batch_size
        eff_lease = lease_seconds or settings.recovery_lease_seconds
        now = utc_now()
        lease_expires = now + timedelta(seconds=eff_lease)
        claimed: list[ClaimedRecoveryTask] = []

        with session_factory() as session:
            with managed_transaction(session):
                rows = self._repo.select_due_tasks_for_claim(
                    session, now=now, batch_size=eff_batch, hospital_id=hospital_id
                )
                for task in rows:
                    was_expired = task.resolution_status == "IN_PROGRESS"
                    lease_token = str(uuid.uuid4())
                    task.retry_count += 1
                    task.resolution_status = "IN_PROGRESS"
                    task.last_attempted_at = now
                    task.next_retry_at = lease_expires
                    claimed_attempt = task.retry_count

                    if task.action_intent_id is not None:
                        intent = session.get(ActionIntent, task.action_intent_id)
                        if intent is not None:
                            payload = dict(intent.payload or {})
                            rec = dict(payload.get("recovery") or {})
                            rec["active_worker_id"] = worker_id
                            rec["active_lease_token"] = lease_token
                            rec["active_attempt"] = claimed_attempt
                            rec["lease_expires_at"] = lease_expires.isoformat()
                            payload["recovery"] = rec
                            intent.payload = payload

                    self._repo.add_audit_event(
                        session,
                        AuditEvent(
                            hospital_id=task.hospital_id,
                            journey_id=task.journey_id,
                            actor_type="RECOVERY_WORKER",
                            actor_id=None,
                            event_type=(
                                "RECOVERY_LEASE_EXPIRED_RECLAIMED"
                                if was_expired
                                else "RECOVERY_LEASE_CLAIMED"
                            ),
                            entity_type="recovery_task",
                            entity_id=task.id,
                            idempotency_key=task.idempotency_key,
                            details={
                                "worker_id": worker_id,
                                "lease_token": lease_token,
                                "attempt": claimed_attempt,
                                "lease_expires_at": lease_expires.isoformat(),
                            },
                        ),
                    )
                    claimed.append(
                        ClaimedRecoveryTask(
                            task_id=task.id,
                            hospital_id=task.hospital_id,
                            journey_id=task.journey_id,
                            action_intent_id=task.action_intent_id,
                            idempotency_key=task.idempotency_key,
                            claimed_attempt=claimed_attempt,
                            max_retries=task.max_retries,
                            worker_id=worker_id,
                            lease_token=lease_token,
                            was_expired_lease=was_expired,
                        )
                    )
        return claimed

    def _append_attempt_history(
        self,
        intent: ActionIntent,
        *,
        attempt: int,
        worker_id: str,
        outcome: str,
        failure_category: str | None,
        detail: str | None,
    ) -> None:
        payload = dict(intent.payload or {})
        rec = dict(payload.get("recovery") or {})
        history = list(rec.get("attempt_history") or [])
        history.append(
            {
                "attempt": attempt,
                "worker_id": worker_id,
                "outcome": outcome,
                "failure_category": failure_category,
                "detail": detail[:240] if detail else None,
                "attempted_at": utc_now().isoformat(),
            }
        )
        # Keep bounded attempt history
        rec["attempt_history"] = history[-20:]
        rec["active_worker_id"] = worker_id
        payload["recovery"] = rec
        intent.payload = payload

    def _record_stale_worker_rejection(
        self,
        session_factory: sessionmaker[Session],
        *,
        claim: ClaimedRecoveryTask,
    ) -> None:
        try:
            with session_factory() as session:
                with managed_transaction(session):
                    self._repo.add_audit_event(
                        session,
                        AuditEvent(
                            hospital_id=claim.hospital_id,
                            journey_id=claim.journey_id,
                            actor_type="RECOVERY_WORKER",
                            actor_id=None,
                            event_type="RECOVERY_STALE_WORKER_REJECTED",
                            entity_type="recovery_task",
                            entity_id=claim.task_id,
                            idempotency_key=claim.idempotency_key,
                            details={
                                "stale_worker_id": claim.worker_id,
                                "stale_attempt": claim.claimed_attempt,
                                "lease_token": claim.lease_token,
                            },
                        ),
                    )
        except Exception:
            pass

    def _escalate_to_handoff_in_tx(
        self,
        session: Session,
        *,
        claim: ClaimedRecoveryTask,
        task: RecoveryTask,
        intent: ActionIntent | None,
        reason_code: str,
        summary_detail: str,
    ) -> tuple[bool, HandoffTask | None]:
        """Fenced escalation creating at most one active HandoffTask with real owner/queue."""
        now = utc_now()
        updated = self._repo.fenced_update_task(
            session,
            task_id=claim.task_id,
            expected_attempt=claim.claimed_attempt,
            values={
                "resolution_status": "ESCALATED_TO_HANDOFF",
                "action_execution_status": "FAILED",
                "workflow_state": "HUMAN_HANDOFF",
                "resolved_at": now,
                "next_retry_at": None,
                "last_error": summary_detail[:300],
            },
        )
        if not updated:
            return False, None

        action_id = intent.id if intent is not None else claim.task_id
        existing_handoff = self._repo.find_active_handoff_for_action(
            session,
            hospital_id=claim.hospital_id,
            journey_id=claim.journey_id,
            action_intent_id=action_id,
        )
        if existing_handoff is not None:
            handoff = existing_handoff
        else:
            staff = self._repo.find_eligible_staff_owner(
                session, hospital_id=claim.hospital_id
            )
            marker = f"[action_intent:{action_id}]"
            action_label = intent.action_type if intent is not None else "UNKNOWN_ACTION"
            handoff = HandoffTask(
                hospital_id=claim.hospital_id,
                journey_id=claim.journey_id,
                patient_id=intent.patient_id if intent is not None else None,
                escalation_reason=reason_code[:128],
                summary=(
                    f"{marker} {action_label} could not be automatically resolved "
                    f"after {claim.claimed_attempt} recovery attempt(s): {summary_detail[:250]}"
                ),
                priority="HIGH",
                queue_name="SUPERVISOR_RECOVERY_QUEUE",
                assigned_staff_id=staff.id if staff is not None else None,
                assigned_at=now if staff is not None else None,
                acknowledged_at=None,  # Never auto-acknowledged
                resolution_status="ASSIGNED" if staff is not None else "OPEN",
                escalation_deadline=now + timedelta(minutes=15),
            )
            session.add(handoff)
            session.flush()

        if intent is not None:
            intent.execution_status = "FAILED"
            payload = dict(intent.payload or {})
            payload["logical_state"] = "ESCALATED"
            payload["handoff_task_id"] = str(handoff.id)
            intent.payload = payload
            intent.error_code = reason_code[:64]
            intent.error_detail = summary_detail[:300]
            self._append_attempt_history(
                intent,
                attempt=claim.claimed_attempt,
                worker_id=claim.worker_id,
                outcome="ESCALATED_TO_HANDOFF",
                failure_category=task.failure_category,
                detail=summary_detail,
            )

        journey = session.get(PatientJourney, claim.journey_id)
        if journey is not None:
            journey.previous_state = journey.current_state
            journey.current_state = "HUMAN_HANDOFF"
            journey.requires_human_handoff = True
            journey.last_activity_at = now

        self._repo.add_audit_event(
            session,
            AuditEvent(
                hospital_id=claim.hospital_id,
                journey_id=claim.journey_id,
                actor_type="RECOVERY_WORKER",
                actor_id=None,
                event_type="RECOVERY_ESCALATED_TO_HANDOFF",
                entity_type="handoff_task",
                entity_id=handoff.id,
                idempotency_key=claim.idempotency_key,
                details={
                    "recovery_task_id": str(claim.task_id),
                    "action_intent_id": str(action_id),
                    "assigned_staff_id": str(handoff.assigned_staff_id)
                    if handoff.assigned_staff_id
                    else None,
                    "queue_name": handoff.queue_name,
                    "reason": reason_code,
                },
            ),
        )
        return True, handoff

    def _schedule_retry_or_escalate(
        self,
        session_factory: sessionmaker[Session],
        *,
        claim: ClaimedRecoveryTask,
        failure_category: str,
        reason_code: str,
        detail: str,
        force_escalate: bool = False,
        settings: Settings | None = None,
    ) -> tuple[str, HandoffTaskSummary | None]:
        cfg = settings or get_settings()
        now = utc_now()
        should_escalate = force_escalate or (claim.claimed_attempt >= claim.max_retries)

        with session_factory() as session:
            with managed_transaction(session):
                task = session.get(RecoveryTask, claim.task_id)
                intent = (
                    session.get(ActionIntent, claim.action_intent_id)
                    if claim.action_intent_id
                    else None
                )
                if task is None:
                    return "TASK_MISSING", None

                if should_escalate:
                    ok, handoff = self._escalate_to_handoff_in_tx(
                        session,
                        claim=claim,
                        task=task,
                        intent=intent,
                        reason_code=reason_code,
                        summary_detail=detail,
                    )
                    if not ok:
                        return "STALE_WORKER_REJECTED", None
                    return (
                        "ESCALATED_TO_HANDOFF",
                        _to_handoff_summary(handoff) if handoff else None,
                    )

                delay = compute_backoff_seconds(
                    claim.claimed_attempt,
                    base_seconds=cfg.recovery_base_backoff_seconds,
                    max_seconds=cfg.recovery_max_backoff_seconds,
                )
                next_retry = now + timedelta(seconds=delay)
                ok = self._repo.fenced_update_task(
                    session,
                    task_id=claim.task_id,
                    expected_attempt=claim.claimed_attempt,
                    values={
                        "resolution_status": "PENDING",
                        "failure_category": failure_category,
                        "next_retry_at": next_retry,
                        "last_error": detail[:300],
                    },
                )
                if not ok:
                    return "STALE_WORKER_REJECTED", None

                if intent is not None:
                    payload = dict(intent.payload or {})
                    payload["logical_state"] = "FAILED_RETRYABLE"
                    intent.payload = payload
                    intent.error_code = reason_code[:64]
                    intent.error_detail = detail[:300]
                    self._append_attempt_history(
                        intent,
                        attempt=claim.claimed_attempt,
                        worker_id=claim.worker_id,
                        outcome="FAILED_RETRYABLE",
                        failure_category=failure_category,
                        detail=f"{detail} (next retry in {delay:.2f}s)",
                    )

                self._repo.add_audit_event(
                    session,
                    AuditEvent(
                        hospital_id=claim.hospital_id,
                        journey_id=claim.journey_id,
                        actor_type="RECOVERY_WORKER",
                        actor_id=None,
                        event_type="RECOVERY_RETRY_SCHEDULED",
                        entity_type="recovery_task",
                        entity_id=claim.task_id,
                        idempotency_key=claim.idempotency_key,
                        details={
                            "attempt": claim.claimed_attempt,
                            "delay_seconds": delay,
                            "next_retry_at": next_retry.isoformat(),
                            "failure_category": failure_category,
                        },
                    ),
                )
                return "FAILED_RETRYABLE", None

    def _finalize_reconciled_in_tx(
        self,
        session: Session,
        *,
        claim: ClaimedRecoveryTask,
        task: RecoveryTask,
        intent: ActionIntent,
        entity_id: uuid.UUID,
        workflow_state: str,
        outcome_label: str,
        detail: str,
    ) -> bool:
        now = utc_now()
        ok = self._repo.fenced_update_task(
            session,
            task_id=claim.task_id,
            expected_attempt=claim.claimed_attempt,
            values={
                "resolution_status": "RECONCILED",
                "action_execution_status": "VERIFIED_COMMITTED",
                "workflow_state": workflow_state,
                "resolved_at": now,
                "next_retry_at": None,
                "last_error": None,
            },
        )
        if not ok:
            return False

        intent.execution_status = "VERIFIED_COMMITTED"
        intent.result_entity_type = "appointment"
        intent.result_entity_id = entity_id
        intent.verified_at = intent.verified_at or now
        intent.error_code = None
        intent.error_detail = None
        payload = dict(intent.payload or {})
        payload["logical_state"] = "VERIFIED_COMMITTED"
        intent.payload = payload
        self._append_attempt_history(
            intent,
            attempt=claim.claimed_attempt,
            worker_id=claim.worker_id,
            outcome=outcome_label,
            failure_category=task.failure_category,
            detail=detail,
        )

        self._repo.add_audit_event(
            session,
            AuditEvent(
                hospital_id=claim.hospital_id,
                journey_id=claim.journey_id,
                actor_type="RECOVERY_WORKER",
                actor_id=None,
                event_type="RECOVERY_RECONCILED",
                entity_type="recovery_task",
                entity_id=claim.task_id,
                idempotency_key=claim.idempotency_key,
                details={
                    "action_intent_id": str(intent.id),
                    "outcome": outcome_label,
                    "entity_id": str(entity_id),
                    "attempt": claim.claimed_attempt,
                    "worker_id": claim.worker_id,
                },
            ),
        )
        return True

    def _reconcile_book_in_tx(
        self,
        session: Session,
        *,
        claim: ClaimedRecoveryTask,
        task: RecoveryTask,
        intent: ActionIntent,
    ) -> tuple[str, uuid.UUID | None, HandoffTaskSummary | None]:
        payload = intent.payload or {}
        planned_id_raw = payload.get("planned_appointment_id") or (
            str(intent.result_entity_id) if intent.result_entity_id else None
        )
        slot_id_raw = payload.get("slot_id")
        dept_id_raw = payload.get("department_id")
        doc_id_raw = payload.get("doctor_id")
        if not planned_id_raw or not slot_id_raw or not dept_id_raw or not doc_id_raw:
            ok, handoff = self._escalate_to_handoff_in_tx(
                session,
                claim=claim,
                task=task,
                intent=intent,
                reason_code="INSUFFICIENT_EVIDENCE",
                summary_detail="Booking intent is missing durable identifiers for safe reconciliation.",
            )
            return (
                ("ESCALATED_TO_HANDOFF", None, _to_handoff_summary(handoff) if handoff else None)
                if ok
                else ("STALE_WORKER_REJECTED", None, None)
            )

        planned_appt_id = uuid.UUID(str(planned_id_raw))
        slot_id = uuid.UUID(str(slot_id_raw))
        dept_id = uuid.UUID(str(dept_id_raw))
        doc_id = uuid.UUID(str(doc_id_raw))

        # Evidence check 1: Look up appointment across ALL statuses (handles subsequent reschedule/cancel)
        existing_appt = self._repo.find_appointment_any_status(
            session, hospital_id=intent.hospital_id, appointment_id=planned_appt_id
        )
        audit_ev = self._repo.find_audit_event_by_key(
            session,
            hospital_id=intent.hospital_id,
            idempotency_key=intent.idempotency_key,
            event_type="APPOINTMENT_BOOKED",
        )

        if existing_appt is not None:
            # Case A: Verified committed (even if subsequently rescheduled or cancelled)
            workflow = (
                existing_appt.status
                if existing_appt.status in {"RESCHEDULED", "CANCELLED"}
                else "VERIFIED_BOOKING"
            )
            ok = self._finalize_reconciled_in_tx(
                session,
                claim=claim,
                task=task,
                intent=intent,
                entity_id=existing_appt.id,
                workflow_state=workflow,
                outcome_label="VERIFIED_COMMITTED",
                detail=f"Confirmed existing appointment {existing_appt.booking_reference} (status={existing_appt.status}).",
            )
            return (
                ("VERIFIED_COMMITTED", existing_appt.id, None)
                if ok
                else ("STALE_WORKER_REJECTED", None, None)
            )

        if audit_ev is not None:
            # Audit event without appointment row indicates contradictory state -> insufficient evidence
            ok, handoff = self._escalate_to_handoff_in_tx(
                session,
                claim=claim,
                task=task,
                intent=intent,
                reason_code="INSUFFICIENT_EVIDENCE",
                summary_detail="Audit evidence found without corresponding appointment record.",
            )
            return (
                ("ESCALATED_TO_HANDOFF", None, _to_handoff_summary(handoff) if handoff else None)
                if ok
                else ("STALE_WORKER_REJECTED", None, None)
            )

        # Case B: Verified not committed -> safe idempotent retry only if slot still AVAILABLE & future
        # Verify fencing BEFORE mutating hospital records
        locked_task = self._repo.lock_task_for_manual_claim(
            session, hospital_id=claim.hospital_id, task_id=claim.task_id
        )
        if (
            locked_task is None
            or locked_task.resolution_status != "IN_PROGRESS"
            or locked_task.retry_count != claim.claimed_attempt
        ):
            return "STALE_WORKER_REJECTED", None, None

        slot = self._appt_repo.lock_slot_for_update(
            session, hospital_id=intent.hospital_id, slot_id=slot_id
        )
        if slot is None or slot.status != "AVAILABLE" or slot.slot_start <= utc_now():
            ok, handoff = self._escalate_to_handoff_in_tx(
                session,
                claim=claim,
                task=task,
                intent=intent,
                reason_code="SLOT_NO_LONGER_AVAILABLE",
                summary_detail=(
                    "Original booking did not commit and target slot is no longer available for safe retry."
                ),
            )
            return (
                ("ESCALATED_TO_HANDOFF", None, _to_handoff_summary(handoff) if handoff else None)
                if ok
                else ("STALE_WORKER_REJECTED", None, None)
            )

        # Check active duplicate patient+doctor appointment before inserting
        dup = session.execute(
            select(Appointment).where(
                Appointment.hospital_id == intent.hospital_id,
                Appointment.patient_id == intent.patient_id,
                Appointment.doctor_id == doc_id,
                Appointment.status == "CONFIRMED",
            )
        ).scalar_one_or_none()
        if dup is not None:
            ok, handoff = self._escalate_to_handoff_in_tx(
                session,
                claim=claim,
                task=task,
                intent=intent,
                reason_code="DUPLICATE_ACTIVE_BOOKING",
                summary_detail="Patient already holds another active confirmed appointment with this doctor.",
            )
            return (
                ("ESCALATED_TO_HANDOFF", None, _to_handoff_summary(handoff) if handoff else None)
                if ok
                else ("STALE_WORKER_REJECTED", None, None)
            )

        booking_ref = str(
            payload.get("planned_booking_reference") or f"CL-{uuid.uuid4().hex[:8].upper()}"
        )
        appt = Appointment(
            id=planned_appt_id,
            hospital_id=intent.hospital_id,
            patient_id=intent.patient_id,  # type: ignore[arg-type]
            department_id=dept_id,
            doctor_id=doc_id,
            slot_id=slot.id,
            journey_id=intent.journey_id,
            booking_reference=booking_ref,
            status="CONFIRMED",
            reason_for_visit=payload.get("reason_for_visit"),
            booked_at=utc_now(),
        )
        session.add(appt)
        session.flush()

        slot.status = "BOOKED"
        slot.version += 1
        slot.hold_expires_at = None

        journey = session.get(PatientJourney, intent.journey_id)
        if journey is not None:
            journey.previous_state = journey.current_state
            journey.current_state = "VERIFIED_BOOKING"
            journey.last_activity_at = utc_now()

        self._repo.add_audit_event(
            session,
            AuditEvent(
                hospital_id=intent.hospital_id,
                journey_id=intent.journey_id,
                actor_type="RECOVERY_WORKER",
                actor_id=None,
                event_type="APPOINTMENT_BOOKED",
                entity_type="appointment",
                entity_id=appt.id,
                idempotency_key=intent.idempotency_key,
                details={
                    "booking_reference": booking_ref,
                    "slot_id": str(slot.id),
                    "recovered_by_worker": claim.worker_id,
                },
            ),
        )

        ok = self._finalize_reconciled_in_tx(
            session,
            claim=claim,
            task=task,
            intent=intent,
            entity_id=appt.id,
            workflow_state="VERIFIED_BOOKING",
            outcome_label="VERIFIED_NOT_COMMITTED_RETRIED",
            detail=f"Original commit was absent; safely executed booking {booking_ref}.",
        )
        return (
            ("VERIFIED_NOT_COMMITTED_RETRIED", appt.id, None)
            if ok
            else ("STALE_WORKER_REJECTED", None, None)
        )

    def _reconcile_reschedule_in_tx(
        self,
        session: Session,
        *,
        claim: ClaimedRecoveryTask,
        task: RecoveryTask,
        intent: ActionIntent,
    ) -> tuple[str, uuid.UUID | None, HandoffTaskSummary | None]:
        payload = intent.payload or {}
        old_id_raw = payload.get("old_appointment_id")
        new_id_raw = payload.get("planned_new_appointment_id") or (
            str(intent.result_entity_id) if intent.result_entity_id else None
        )
        new_slot_raw = payload.get("new_slot_id")
        if not old_id_raw or not new_id_raw or not new_slot_raw:
            ok, handoff = self._escalate_to_handoff_in_tx(
                session,
                claim=claim,
                task=task,
                intent=intent,
                reason_code="INSUFFICIENT_EVIDENCE",
                summary_detail="Reschedule intent lacks durable identifiers for reconciliation.",
            )
            return (
                ("ESCALATED_TO_HANDOFF", None, _to_handoff_summary(handoff) if handoff else None)
                if ok
                else ("STALE_WORKER_REJECTED", None, None)
            )

        old_appt_id = uuid.UUID(str(old_id_raw))
        planned_new_id = uuid.UUID(str(new_id_raw))
        new_slot_id = uuid.UUID(str(new_slot_raw))

        new_appt = self._repo.find_appointment_any_status(
            session, hospital_id=intent.hospital_id, appointment_id=planned_new_id
        )
        old_appt = self._repo.find_appointment_any_status(
            session, hospital_id=intent.hospital_id, appointment_id=old_appt_id
        )
        audit_ev = self._repo.find_audit_event_by_key(
            session,
            hospital_id=intent.hospital_id,
            idempotency_key=intent.idempotency_key,
            event_type="APPOINTMENT_RESCHEDULED",
        )

        if new_appt is not None and (old_appt is not None and old_appt.status == "RESCHEDULED"):
            ok = self._finalize_reconciled_in_tx(
                session,
                claim=claim,
                task=task,
                intent=intent,
                entity_id=new_appt.id,
                workflow_state="RESCHEDULED",
                outcome_label="VERIFIED_COMMITTED",
                detail=f"Verified rescheduled appointment {new_appt.booking_reference} (status={new_appt.status}).",
            )
            return (
                ("VERIFIED_COMMITTED", new_appt.id, None)
                if ok
                else ("STALE_WORKER_REJECTED", None, None)
            )

        if audit_ev is not None or (old_appt is None):
            ok, handoff = self._escalate_to_handoff_in_tx(
                session,
                claim=claim,
                task=task,
                intent=intent,
                reason_code="INSUFFICIENT_EVIDENCE",
                summary_detail="Inconsistent reschedule evidence; escalated to staff.",
            )
            return (
                ("ESCALATED_TO_HANDOFF", None, _to_handoff_summary(handoff) if handoff else None)
                if ok
                else ("STALE_WORKER_REJECTED", None, None)
            )

        # Case B: Verified not committed -> retry ONLY if old_appt is still CONFIRMED & new_slot AVAILABLE
        locked_task = self._repo.lock_task_for_manual_claim(
            session, hospital_id=claim.hospital_id, task_id=claim.task_id
        )
        if (
            locked_task is None
            or locked_task.resolution_status != "IN_PROGRESS"
            or locked_task.retry_count != claim.claimed_attempt
        ):
            return "STALE_WORKER_REJECTED", None, None

        locked_old = self._appt_repo.lock_appointment_for_update(
            session, appointment_id=old_appt_id
        )
        if locked_old is None or locked_old.status != "CONFIRMED":
            ok, handoff = self._escalate_to_handoff_in_tx(
                session,
                claim=claim,
                task=task,
                intent=intent,
                reason_code="APPOINTMENT_STATE_CHANGED",
                summary_detail="Original appointment is no longer CONFIRMED; preserving current appointment state.",
            )
            return (
                ("ESCALATED_TO_HANDOFF", None, _to_handoff_summary(handoff) if handoff else None)
                if ok
                else ("STALE_WORKER_REJECTED", None, None)
            )

        slots = self._appt_repo.lock_slots_ordered_for_update(
            session,
            hospital_id=intent.hospital_id,
            slot_ids=[locked_old.slot_id, new_slot_id],
        )
        old_slot = slots.get(locked_old.slot_id)
        new_slot = slots.get(new_slot_id)
        if (
            old_slot is None
            or new_slot is None
            or new_slot.status != "AVAILABLE"
            or new_slot.slot_start <= utc_now()
        ):
            # Original appointment remains CONFIRMED untouched!
            ok, handoff = self._escalate_to_handoff_in_tx(
                session,
                claim=claim,
                task=task,
                intent=intent,
                reason_code="NEW_SLOT_UNAVAILABLE",
                summary_detail="Replacement slot unavailable during reschedule recovery; original appointment preserved.",
            )
            return (
                ("ESCALATED_TO_HANDOFF", None, _to_handoff_summary(handoff) if handoff else None)
                if ok
                else ("STALE_WORKER_REJECTED", None, None)
            )

        locked_old.status = "RESCHEDULED"
        session.flush()
        if old_slot.status == "BOOKED":
            old_slot.status = "AVAILABLE"
            old_slot.version += 1
        new_slot.status = "BOOKED"
        new_slot.version += 1
        new_slot.hold_expires_at = None

        booking_ref = str(
            payload.get("planned_new_booking_reference") or f"CL-{uuid.uuid4().hex[:8].upper()}"
        )
        created_new = Appointment(
            id=planned_new_id,
            hospital_id=locked_old.hospital_id,
            patient_id=locked_old.patient_id,
            department_id=new_slot.department_id,
            doctor_id=new_slot.doctor_id,
            slot_id=new_slot.id,
            journey_id=intent.journey_id,
            rescheduled_from_appointment_id=locked_old.id,
            booking_reference=booking_ref,
            status="CONFIRMED",
            reason_for_visit=payload.get("reason") or locked_old.reason_for_visit,
            booked_at=utc_now(),
        )
        session.add(created_new)
        session.flush()

        journey = session.get(PatientJourney, intent.journey_id)
        if journey is not None:
            journey.previous_state = journey.current_state
            journey.current_state = "RESCHEDULED"
            journey.last_activity_at = utc_now()

        self._repo.add_audit_event(
            session,
            AuditEvent(
                hospital_id=intent.hospital_id,
                journey_id=intent.journey_id,
                actor_type="RECOVERY_WORKER",
                actor_id=None,
                event_type="APPOINTMENT_RESCHEDULED",
                entity_type="appointment",
                entity_id=created_new.id,
                idempotency_key=intent.idempotency_key,
                details={
                    "previous_appointment_id": str(locked_old.id),
                    "new_slot_id": str(new_slot.id),
                    "recovered_by_worker": claim.worker_id,
                },
            ),
        )

        ok = self._finalize_reconciled_in_tx(
            session,
            claim=claim,
            task=task,
            intent=intent,
            entity_id=created_new.id,
            workflow_state="RESCHEDULED",
            outcome_label="VERIFIED_NOT_COMMITTED_RETRIED",
            detail=f"Safely completed interrupted reschedule {booking_ref}.",
        )
        return (
            ("VERIFIED_NOT_COMMITTED_RETRIED", created_new.id, None)
            if ok
            else ("STALE_WORKER_REJECTED", None, None)
        )

    def _reconcile_cancel_in_tx(
        self,
        session: Session,
        *,
        claim: ClaimedRecoveryTask,
        task: RecoveryTask,
        intent: ActionIntent,
    ) -> tuple[str, uuid.UUID | None, HandoffTaskSummary | None]:
        payload = intent.payload or {}
        appt_id_raw = payload.get("appointment_id") or (
            str(intent.result_entity_id) if intent.result_entity_id else None
        )
        if not appt_id_raw:
            ok, handoff = self._escalate_to_handoff_in_tx(
                session,
                claim=claim,
                task=task,
                intent=intent,
                reason_code="INSUFFICIENT_EVIDENCE",
                summary_detail="Cancellation intent lacks appointment_id.",
            )
            return (
                ("ESCALATED_TO_HANDOFF", None, _to_handoff_summary(handoff) if handoff else None)
                if ok
                else ("STALE_WORKER_REJECTED", None, None)
            )

        appt_id = uuid.UUID(str(appt_id_raw))
        appt = self._repo.find_appointment_any_status(
            session, hospital_id=intent.hospital_id, appointment_id=appt_id
        )
        audit_ev = self._repo.find_audit_event_by_key(
            session,
            hospital_id=intent.hospital_id,
            idempotency_key=intent.idempotency_key,
            event_type="APPOINTMENT_CANCELLED",
        )

        if appt is None:
            ok, handoff = self._escalate_to_handoff_in_tx(
                session,
                claim=claim,
                task=task,
                intent=intent,
                reason_code="INSUFFICIENT_EVIDENCE",
                summary_detail="Target appointment not found during cancellation recovery.",
            )
            return (
                ("ESCALATED_TO_HANDOFF", None, _to_handoff_summary(handoff) if handoff else None)
                if ok
                else ("STALE_WORKER_REJECTED", None, None)
            )

        # Case A: AuditEvent or confirmed cancellation proof -> do not disturb slot (might be rebooked later!)
        if audit_ev is not None or (
            appt.status == "CANCELLED" and appt.cancelled_at is not None
        ):
            ok = self._finalize_reconciled_in_tx(
                session,
                claim=claim,
                task=task,
                intent=intent,
                entity_id=appt.id,
                workflow_state="CANCELLED",
                outcome_label="VERIFIED_COMMITTED",
                detail=f"Verified cancellation of {appt.booking_reference}.",
            )
            return (
                ("VERIFIED_COMMITTED", appt.id, None)
                if ok
                else ("STALE_WORKER_REJECTED", None, None)
            )

        # Case B: Verified not committed -> retry cancellation ONLY if still CONFIRMED
        locked_task = self._repo.lock_task_for_manual_claim(
            session, hospital_id=claim.hospital_id, task_id=claim.task_id
        )
        if (
            locked_task is None
            or locked_task.resolution_status != "IN_PROGRESS"
            or locked_task.retry_count != claim.claimed_attempt
        ):
            return "STALE_WORKER_REJECTED", None, None

        locked_appt = self._appt_repo.lock_appointment_for_update(
            session, appointment_id=appt_id
        )
        if locked_appt is None or locked_appt.status != "CONFIRMED":
            ok, handoff = self._escalate_to_handoff_in_tx(
                session,
                claim=claim,
                task=task,
                intent=intent,
                reason_code="APPOINTMENT_STATE_CHANGED",
                summary_detail=f"Appointment status changed to {locked_appt.status if locked_appt else 'UNKNOWN'} before cancellation recovery.",
            )
            return (
                ("ESCALATED_TO_HANDOFF", None, _to_handoff_summary(handoff) if handoff else None)
                if ok
                else ("STALE_WORKER_REJECTED", None, None)
            )

        slot = self._appt_repo.lock_slot_for_update(
            session, hospital_id=locked_appt.hospital_id, slot_id=locked_appt.slot_id
        )
        now = utc_now()
        locked_appt.status = "CANCELLED"
        locked_appt.cancelled_at = now
        locked_appt.cancellation_reason = (
            payload.get("cancellation_reason") or "Cancelled via recovery reconciliation"
        )
        actor_type_raw = str(payload.get("actor_type") or "SYSTEM")
        locked_appt.cancelled_by_type = (
            actor_type_raw if actor_type_raw in {"PATIENT", "STAFF", "SYSTEM"} else "SYSTEM"
        )
        actor_id_raw = payload.get("actor_id")
        locked_appt.cancelled_by_id = uuid.UUID(str(actor_id_raw)) if actor_id_raw else None

        if slot is not None and slot.status == "BOOKED":
            slot.status = "AVAILABLE"
            slot.version += 1

        journey = session.get(PatientJourney, intent.journey_id)
        if journey is not None:
            journey.previous_state = journey.current_state
            journey.current_state = "CANCELLED"
            journey.last_activity_at = now

        self._repo.add_audit_event(
            session,
            AuditEvent(
                hospital_id=intent.hospital_id,
                journey_id=intent.journey_id,
                actor_type="RECOVERY_WORKER",
                actor_id=None,
                event_type="APPOINTMENT_CANCELLED",
                entity_type="appointment",
                entity_id=locked_appt.id,
                idempotency_key=intent.idempotency_key,
                details={
                    "booking_reference": locked_appt.booking_reference,
                    "recovered_by_worker": claim.worker_id,
                },
            ),
        )

        ok = self._finalize_reconciled_in_tx(
            session,
            claim=claim,
            task=task,
            intent=intent,
            entity_id=locked_appt.id,
            workflow_state="CANCELLED",
            outcome_label="VERIFIED_NOT_COMMITTED_RETRIED",
            detail=f"Safely completed interrupted cancellation of {locked_appt.booking_reference}.",
        )
        return (
            ("VERIFIED_NOT_COMMITTED_RETRIED", locked_appt.id, None)
            if ok
            else ("STALE_WORKER_REJECTED", None, None)
        )

    def process_claimed_task(
        self,
        session_factory: sessionmaker[Session],
        *,
        claim: ClaimedRecoveryTask,
        settings: Settings | None = None,
    ) -> tuple[str, uuid.UUID | None, HandoffTaskSummary | None]:
        """Reconcile a single claimed recovery task with lease-fencing and fault handling."""
        try:
            maybe_inject_fault("WORKER_INTERRUPTION")
            maybe_inject_fault("WORKER_LEASE_EXPIRATION")
            maybe_inject_fault("PERMANENT_RECOVERY_FAILURE")
            maybe_inject_fault("TEMP_DB_FAILURE")

            with session_factory() as session:
                with managed_transaction(session):
                    task = session.get(RecoveryTask, claim.task_id)
                    if task is None:
                        return "TASK_MISSING", None, None
                    if (
                        task.resolution_status != "IN_PROGRESS"
                        or task.retry_count != claim.claimed_attempt
                    ):
                        self._record_stale_worker_rejection(session_factory, claim=claim)
                        return "STALE_WORKER_REJECTED", None, None

                    intent = (
                        session.get(ActionIntent, claim.action_intent_id)
                        if claim.action_intent_id
                        else None
                    )
                    if intent is None:
                        ok, handoff = self._escalate_to_handoff_in_tx(
                            session,
                            claim=claim,
                            task=task,
                            intent=None,
                            reason_code="INSUFFICIENT_EVIDENCE",
                            summary_detail="ActionIntent record missing for recovery task.",
                        )
                        return (
                            (
                                "ESCALATED_TO_HANDOFF",
                                None,
                                _to_handoff_summary(handoff) if handoff else None,
                            )
                            if ok
                            else ("STALE_WORKER_REJECTED", None, None)
                        )

                    if intent.action_type == "BOOK_APPOINTMENT":
                        outcome, eid, handoff_summary = self._reconcile_book_in_tx(
                            session, claim=claim, task=task, intent=intent
                        )
                    elif intent.action_type == "RESCHEDULE_APPOINTMENT":
                        outcome, eid, handoff_summary = self._reconcile_reschedule_in_tx(
                            session, claim=claim, task=task, intent=intent
                        )
                    elif intent.action_type == "CANCEL_APPOINTMENT":
                        outcome, eid, handoff_summary = self._reconcile_cancel_in_tx(
                            session, claim=claim, task=task, intent=intent
                        )
                    else:
                        ok, handoff = self._escalate_to_handoff_in_tx(
                            session,
                            claim=claim,
                            task=task,
                            intent=intent,
                            reason_code="UNSUPPORTED_ACTION_TYPE",
                            summary_detail=f"Unsupported action type {intent.action_type}.",
                        )
                        outcome = "ESCALATED_TO_HANDOFF" if ok else "STALE_WORKER_REJECTED"
                        eid = None
                        handoff_summary = _to_handoff_summary(handoff) if handoff else None

            if outcome == "STALE_WORKER_REJECTED":
                self._record_stale_worker_rejection(session_factory, claim=claim)
            return outcome, eid, handoff_summary

        except InjectedLeaseExpirationError:
            # Worker intentionally drops/stalls without finalizing so lease expires
            return "LEASE_STALLED", None, None
        except InjectedPermanentRecoveryError as exc:
            outcome, handoff_summary = self._schedule_retry_or_escalate(
                session_factory,
                claim=claim,
                failure_category="PROCESS_CRASH",
                reason_code="PERMANENT_RECOVERY_FAILURE",
                detail=str(exc),
                force_escalate=True,
                settings=settings,
            )
            return outcome, None, handoff_summary
        except InjectedFaultError as exc:
            if exc.point == "WORKER_INTERRUPTION":
                return "WORKER_INTERRUPTED", None, None
            outcome, handoff_summary = self._schedule_retry_or_escalate(
                session_factory,
                claim=claim,
                failure_category="PROCESS_CRASH",
                reason_code=exc.point,
                detail=str(exc),
                settings=settings,
            )
            return outcome, None, handoff_summary
        except (DatabaseUnavailableError, DatabaseError, SQLAlchemyError, DatabaseIntegrityError, IntegrityError) as exc:
            outcome, handoff_summary = self._schedule_retry_or_escalate(
                session_factory,
                claim=claim,
                failure_category="DB_TIMEOUT",
                reason_code="RECOVERY_DB_ERROR",
                detail=sanitize_db_error(exc),
                settings=settings,
            )
            return outcome, None, handoff_summary

    def run_worker_cycle(
        self,
        session_factory: sessionmaker[Session],
        *,
        worker_id: str,
        hospital_id: uuid.UUID | None = None,
        abandoned_threshold_seconds: int | None = None,
        batch_size: int | None = None,
        lease_seconds: int | None = None,
        settings: Settings | None = None,
    ) -> dict[str, Any]:
        """Run one full per-tenant discovery + SKIP LOCKED claim + reconciliation cycle."""
        cfg = settings or get_settings()
        eff_batch = batch_size or cfg.recovery_worker_batch_size

        if hospital_id is not None:
            target_hospitals = [hospital_id]
        else:
            clear_active_tenant_context()
            with session_factory() as session:
                target_hospitals = list(
                    session.execute(
                        select(Hospital.id)
                        .where(Hospital.is_active.is_(True))
                        .order_by(Hospital.created_at.asc())
                    )
                    .scalars()
                    .all()
                )

        from app.services.handoff_service import HandoffService

        handoff_svc = HandoffService(self._repo)
        total_discovered = 0
        total_claimed = 0
        outcomes: list[dict[str, Any]] = []
        total_escalated = 0

        for hid in target_hospitals:
            set_active_worker_context(hospital_id=hid, worker_id=worker_id)
            try:
                total_discovered += self.discover_abandoned_actions(
                    session_factory,
                    hospital_id=hid,
                    abandoned_threshold_seconds=abandoned_threshold_seconds,
                )
                remaining_batch = eff_batch - total_claimed
                if remaining_batch > 0:
                    claims = self.claim_due_tasks(
                        session_factory,
                        worker_id=worker_id,
                        hospital_id=hid,
                        batch_size=remaining_batch,
                        lease_seconds=lease_seconds,
                    )
                    total_claimed += len(claims)
                    for claim in claims:
                        outcome, entity_id, handoff = self.process_claimed_task(
                            session_factory, claim=claim, settings=cfg
                        )
                        outcomes.append(
                            {
                                "task_id": str(claim.task_id),
                                "outcome": outcome,
                                "entity_id": str(entity_id) if entity_id else None,
                                "handoff_id": str(handoff.id) if handoff else None,
                            }
                        )
                overdue_res = handoff_svc.escalate_overdue_handoffs(
                    session_factory,
                    hospital_id=hid,
                    actor_type="RECOVERY_WORKER",
                )
                total_escalated += overdue_res.escalated_count
            finally:
                clear_active_tenant_context()

        return {
            "discovered_abandoned": total_discovered,
            "claimed": total_claimed,
            "outcomes": outcomes,
            "overdue_handoffs_escalated": total_escalated,
        }

    # --- Protected Read & Manual Retry API Operations ---

    def get_action_status(
        self,
        session_factory: sessionmaker[Session],
        *,
        auth: AuthContext,
        action_id: uuid.UUID,
    ) -> ActionIntentResponse:
        try:
            with session_factory() as session:
                intent = self._repo.get_action_intent(session, action_id=action_id)
                if intent is None:
                    raise ActionNotFoundError()

                if intent.patient_id is not None:
                    auth.require_patient_scope(
                        target_hospital_id=intent.hospital_id,
                        target_patient_id=intent.patient_id,
                        staff_permission="recovery:read",
                        self_permission="appointments:read:self",
                    )
                else:
                    auth.require_hospital(intent.hospital_id)
                    auth.require_permission("recovery:read")

                task = self._repo.get_recovery_task_by_key(
                    session,
                    hospital_id=intent.hospital_id,
                    idempotency_key=intent.idempotency_key,
                )
                handoff = self._repo.find_active_handoff_for_action(
                    session,
                    hospital_id=intent.hospital_id,
                    journey_id=intent.journey_id,
                    action_intent_id=intent.id,
                )
                if handoff is None and (intent.payload or {}).get("handoff_task_id"):
                    handoff = self._repo.get_handoff_by_id(
                        session,
                        hospital_id=intent.hospital_id,
                        handoff_id=uuid.UUID(str((intent.payload or {})["handoff_task_id"])),
                    )
                return _to_action_response(intent, task=task, handoff=handoff)
        except (ActionNotFoundError,):
            raise
        except SQLAlchemyError as exc:
            raise DatabaseUnavailableError(
                f"Unable to query action intent ({sanitize_db_error(exc).split(':')[0]})."
            ) from exc

    def get_journey_status(
        self,
        session_factory: sessionmaker[Session],
        *,
        auth: AuthContext,
        journey_id: uuid.UUID,
    ) -> PatientJourneyResponse:
        try:
            with session_factory() as session:
                journey = self._repo.get_journey(session, journey_id=journey_id)
                if journey is None:
                    raise JourneyNotFoundError()

                if journey.patient_id is not None:
                    auth.require_patient_scope(
                        target_hospital_id=journey.hospital_id,
                        target_patient_id=journey.patient_id,
                        staff_permission="recovery:read",
                        self_permission="appointments:read:self",
                    )
                else:
                    auth.require_hospital(journey.hospital_id)
                    auth.require_permission("recovery:read")

                actions = self._repo.list_journey_actions(
                    session, hospital_id=journey.hospital_id, journey_id=journey.id
                )
                tasks = self._repo.list_journey_recovery_tasks(
                    session, hospital_id=journey.hospital_id, journey_id=journey.id
                )
                handoffs = self._repo.list_journey_handoffs(
                    session, hospital_id=journey.hospital_id, journey_id=journey.id
                )
                task_by_key = {t.idempotency_key: t for t in tasks}
                return PatientJourneyResponse(
                    id=journey.id,
                    hospital_id=journey.hospital_id,
                    patient_id=journey.patient_id,
                    channel=journey.channel,
                    current_state=journey.current_state,
                    previous_state=journey.previous_state,
                    intent_type=journey.intent_type,
                    language=journey.language,
                    urgency_level=journey.urgency_level,
                    requires_human_handoff=journey.requires_human_handoff,
                    started_at=journey.started_at,
                    last_activity_at=journey.last_activity_at,
                    ended_at=journey.ended_at,
                    actions=[
                        _to_action_response(
                            a, task=task_by_key.get(a.idempotency_key)
                        )
                        for a in actions
                    ],
                    recovery_tasks=[
                        _to_recovery_summary(
                            t,
                            next(
                                (a for a in actions if a.id == t.action_intent_id),
                                None,
                            ),
                        )
                        for t in tasks
                    ],
                    handoff_tasks=[_to_handoff_summary(h) for h in handoffs],
                )
        except JourneyNotFoundError:
            raise
        except SQLAlchemyError as exc:
            raise DatabaseUnavailableError(
                f"Unable to query patient journey ({sanitize_db_error(exc).split(':')[0]})."
            ) from exc

    def list_recovery_tasks(
        self,
        session_factory: sessionmaker[Session],
        *,
        auth: AuthContext,
        resolution_status: str | None = None,
        failure_category: str | None = None,
        limit: int = 100,
    ) -> RecoveryTaskListResponse:
        auth.require_permission("recovery:read")
        try:
            with session_factory() as session:
                tasks = self._repo.list_recovery_tasks(
                    session,
                    hospital_id=auth.hospital_id,
                    resolution_status=resolution_status,
                    failure_category=failure_category,
                    limit=limit,
                )
                intent_ids = [t.action_intent_id for t in tasks if t.action_intent_id]
                intents_map: dict[uuid.UUID, ActionIntent] = {}
                if intent_ids:
                    rows = (
                        session.execute(
                            select(ActionIntent).where(ActionIntent.id.in_(intent_ids))
                        )
                        .scalars()
                        .all()
                    )
                    intents_map = {r.id: r for r in rows}
                items = [
                    _to_recovery_summary(
                        t, intents_map.get(t.action_intent_id) if t.action_intent_id else None
                    )
                    for t in tasks
                ]
                return RecoveryTaskListResponse(items=items, total=len(items))
        except SQLAlchemyError as exc:
            raise DatabaseUnavailableError(
                f"Unable to list recovery tasks ({sanitize_db_error(exc).split(':')[0]})."
            ) from exc

    def get_recovery_task(
        self,
        session_factory: sessionmaker[Session],
        *,
        auth: AuthContext,
        task_id: uuid.UUID,
    ) -> RecoveryTaskSummary:
        auth.require_permission("recovery:read")
        try:
            with session_factory() as session:
                task = self._repo.get_recovery_task(session, task_id=task_id)
                if task is None:
                    raise RecoveryTaskNotFoundError()
                auth.require_hospital(task.hospital_id)
                intent = (
                    session.get(ActionIntent, task.action_intent_id)
                    if task.action_intent_id
                    else None
                )
                return _to_recovery_summary(task, intent)
        except RecoveryTaskNotFoundError:
            raise
        except SQLAlchemyError as exc:
            raise DatabaseUnavailableError(
                f"Unable to query recovery task ({sanitize_db_error(exc).split(':')[0]})."
            ) from exc

    def manual_retry_task(
        self,
        session_factory: sessionmaker[Session],
        *,
        auth: AuthContext,
        task_id: uuid.UUID,
        settings: Settings | None = None,
    ) -> RecoveryRetryResponse:
        """Staff-triggered recovery retry respecting retry limits, leases, and reconciliation."""
        auth.require_permission("recovery:retry")
        cfg = settings or get_settings()
        worker_id = f"manual-staff:{auth.actor_id}"
        now = utc_now()
        lease_expires = now + timedelta(seconds=cfg.recovery_lease_seconds)

        try:
            with session_factory() as session:
                with managed_transaction(session):
                    task = self._repo.get_recovery_task(session, task_id=task_id)
                    if task is None:
                        raise RecoveryTaskNotFoundError()
                    auth.require_hospital(task.hospital_id)

                    locked = self._repo.lock_task_for_manual_claim(
                        session, hospital_id=auth.hospital_id, task_id=task_id
                    )
                    assert locked is not None
                    if locked.resolution_status in {
                        "RECONCILED",
                        "ESCALATED_TO_HANDOFF",
                        "EXHAUSTED",
                        "CANCELLED",
                    }:
                        raise RecoveryStateError(
                            f"Recovery task cannot be retried in status {locked.resolution_status}."
                        )
                    if (
                        locked.resolution_status == "IN_PROGRESS"
                        and locked.next_retry_at is not None
                        and locked.next_retry_at > now
                    ):
                        raise RecoveryStateError(
                            "Recovery task currently has an active worker lease."
                        )
                    if locked.retry_count >= locked.max_retries:
                        raise RecoveryStateError(
                            "Recovery task has reached its maximum retry budget."
                        )

                    lease_token = str(uuid.uuid4())
                    locked.retry_count += 1
                    locked.resolution_status = "IN_PROGRESS"
                    locked.last_attempted_at = now
                    locked.next_retry_at = lease_expires
                    claim = ClaimedRecoveryTask(
                        task_id=locked.id,
                        hospital_id=locked.hospital_id,
                        journey_id=locked.journey_id,
                        action_intent_id=locked.action_intent_id,
                        idempotency_key=locked.idempotency_key,
                        claimed_attempt=locked.retry_count,
                        max_retries=locked.max_retries,
                        worker_id=worker_id,
                        lease_token=lease_token,
                        was_expired_lease=False,
                    )
                    self._repo.add_audit_event(
                        session,
                        AuditEvent(
                            hospital_id=locked.hospital_id,
                            journey_id=locked.journey_id,
                            actor_type=auth.actor_type,
                            actor_id=auth.actor_id,
                            event_type="RECOVERY_MANUAL_RETRY_TRIGGERED",
                            entity_type="recovery_task",
                            entity_id=locked.id,
                            idempotency_key=locked.idempotency_key,
                            details={
                                "attempt": claim.claimed_attempt,
                                "lease_token": lease_token,
                            },
                        ),
                    )
        except (RecoveryTaskNotFoundError, RecoveryStateError):
            raise
        except SQLAlchemyError as exc:
            raise DatabaseUnavailableError(
                f"Database unavailable while claiming recovery task ({sanitize_db_error(exc).split(':')[0]})."
            ) from exc

        outcome, entity_id, handoff_summary = self.process_claimed_task(
            session_factory, claim=claim, settings=cfg
        )

        with session_factory() as session:
            updated_task = self._repo.get_recovery_task(session, task_id=task_id)
            assert updated_task is not None
            intent = (
                session.get(ActionIntent, updated_task.action_intent_id)
                if updated_task.action_intent_id
                else None
            )
            logical_state = (
                str((intent.payload or {}).get("logical_state") or intent.execution_status)
                if intent
                else updated_task.action_execution_status
            )
            return RecoveryRetryResponse(
                task=_to_recovery_summary(updated_task, intent),
                action_execution_status=(
                    intent.execution_status if intent else updated_task.action_execution_status
                ),
                logical_state=logical_state,
                reconciliation_outcome=outcome,
                verified_entity_id=entity_id,
                handoff_task=handoff_summary,
            )
