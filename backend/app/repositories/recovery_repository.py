"""PostgreSQL repository for recovery ledger, abandoned action discovery, and handoffs."""

from __future__ import annotations

from datetime import datetime
import uuid

from sqlalchemy import and_, exists, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models import (
    ActionIntent,
    Appointment,
    AppointmentSlot,
    AuditEvent,
    HandoffTask,
    PatientJourney,
    RecoveryTask,
    StaffProfile,
)


class RecoveryRepository:
    """Data-access layer using PostgreSQL SKIP LOCKED, fencing, and evidence queries."""

    def get_action_intent(
        self, session: Session, *, action_id: uuid.UUID
    ) -> ActionIntent | None:
        return session.execute(
            select(ActionIntent).where(ActionIntent.id == action_id)
        ).scalar_one_or_none()

    def get_journey(
        self, session: Session, *, journey_id: uuid.UUID
    ) -> PatientJourney | None:
        return session.execute(
            select(PatientJourney).where(PatientJourney.id == journey_id)
        ).scalar_one_or_none()

    def list_journey_actions(
        self, session: Session, *, hospital_id: uuid.UUID, journey_id: uuid.UUID
    ) -> list[ActionIntent]:
        return list(
            session.execute(
                select(ActionIntent)
                .where(
                    ActionIntent.hospital_id == hospital_id,
                    ActionIntent.journey_id == journey_id,
                )
                .order_by(ActionIntent.created_at.asc())
            )
            .scalars()
            .all()
        )

    def get_recovery_task(
        self, session: Session, *, task_id: uuid.UUID
    ) -> RecoveryTask | None:
        return session.execute(
            select(RecoveryTask).where(RecoveryTask.id == task_id)
        ).scalar_one_or_none()

    def get_recovery_task_by_key(
        self,
        session: Session,
        *,
        hospital_id: uuid.UUID,
        idempotency_key: str,
    ) -> RecoveryTask | None:
        return session.execute(
            select(RecoveryTask).where(
                RecoveryTask.hospital_id == hospital_id,
                RecoveryTask.idempotency_key == idempotency_key,
            )
        ).scalar_one_or_none()

    def list_recovery_tasks(
        self,
        session: Session,
        *,
        hospital_id: uuid.UUID,
        resolution_status: str | None = None,
        failure_category: str | None = None,
        limit: int = 100,
    ) -> list[RecoveryTask]:
        stmt = select(RecoveryTask).where(RecoveryTask.hospital_id == hospital_id)
        if resolution_status:
            stmt = stmt.where(RecoveryTask.resolution_status == resolution_status)
        if failure_category:
            stmt = stmt.where(RecoveryTask.failure_category == failure_category)
        stmt = stmt.order_by(RecoveryTask.created_at.desc()).limit(limit)
        return list(session.execute(stmt).scalars().all())

    def list_journey_recovery_tasks(
        self, session: Session, *, hospital_id: uuid.UUID, journey_id: uuid.UUID
    ) -> list[RecoveryTask]:
        return list(
            session.execute(
                select(RecoveryTask)
                .where(
                    RecoveryTask.hospital_id == hospital_id,
                    RecoveryTask.journey_id == journey_id,
                )
                .order_by(RecoveryTask.created_at.asc())
            )
            .scalars()
            .all()
        )

    def list_journey_handoffs(
        self, session: Session, *, hospital_id: uuid.UUID, journey_id: uuid.UUID
    ) -> list[HandoffTask]:
        return list(
            session.execute(
                select(HandoffTask)
                .where(
                    HandoffTask.hospital_id == hospital_id,
                    HandoffTask.journey_id == journey_id,
                )
                .order_by(HandoffTask.created_at.asc())
            )
            .scalars()
            .all()
        )

    def get_handoff_by_id(
        self, session: Session, *, hospital_id: uuid.UUID, handoff_id: uuid.UUID
    ) -> HandoffTask | None:
        return session.execute(
            select(HandoffTask).where(
                HandoffTask.hospital_id == hospital_id,
                HandoffTask.id == handoff_id,
            )
        ).scalar_one_or_none()

    def upsert_recovery_task(
        self,
        session: Session,
        *,
        hospital_id: uuid.UUID,
        journey_id: uuid.UUID,
        action_intent_id: uuid.UUID,
        workflow_state: str,
        action_execution_status: str,
        idempotency_key: str,
        max_retries: int,
        failure_category: str,
        next_retry_at: datetime | None,
        last_error: str | None,
    ) -> RecoveryTask:
        """Create recovery task idempotently; prevents duplicates via unique constraint."""
        stmt = (
            pg_insert(RecoveryTask)
            .values(
                hospital_id=hospital_id,
                journey_id=journey_id,
                action_intent_id=action_intent_id,
                workflow_state=workflow_state,
                action_execution_status=action_execution_status,
                idempotency_key=idempotency_key,
                retry_count=0,
                max_retries=max_retries,
                failure_category=failure_category,
                next_retry_at=next_retry_at,
                resolution_status="PENDING",
                last_error=last_error,
            )
            .on_conflict_do_nothing(
                index_elements=["hospital_id", "idempotency_key"]
            )
        )
        session.execute(stmt)
        session.flush()
        task = self.get_recovery_task_by_key(
            session, hospital_id=hospital_id, idempotency_key=idempotency_key
        )
        assert task is not None
        return task

    def find_abandoned_action_intents(
        self,
        session: Session,
        *,
        cutoff_time: datetime,
        hospital_id: uuid.UUID | None = None,
        limit: int = 25,
    ) -> list[ActionIntent]:
        """Find unresolved PENDING/IN_PROGRESS/COMMIT_UNKNOWN intents lacking a recovery task."""
        has_task = exists().where(
            and_(
                RecoveryTask.hospital_id == ActionIntent.hospital_id,
                RecoveryTask.idempotency_key == ActionIntent.idempotency_key,
            )
        )
        stmt = select(ActionIntent).where(
            ActionIntent.execution_status.in_(
                ["PENDING", "IN_PROGRESS", "COMMIT_UNKNOWN"]
            ),
            ActionIntent.updated_at <= cutoff_time,
            ~has_task,
        )
        if hospital_id is not None:
            stmt = stmt.where(ActionIntent.hospital_id == hospital_id)
        stmt = stmt.order_by(ActionIntent.updated_at.asc()).limit(limit)
        return list(session.execute(stmt).scalars().all())

    def select_due_tasks_for_claim(
        self,
        session: Session,
        *,
        now: datetime,
        batch_size: int,
        hospital_id: uuid.UUID | None = None,
    ) -> list[RecoveryTask]:
        """Claim pending or expired-lease tasks safely across concurrent workers."""
        stmt = select(RecoveryTask).where(
            or_(
                and_(
                    RecoveryTask.resolution_status == "PENDING",
                    or_(
                        RecoveryTask.next_retry_at.is_(None),
                        RecoveryTask.next_retry_at <= now,
                    ),
                ),
                and_(
                    RecoveryTask.resolution_status == "IN_PROGRESS",
                    RecoveryTask.next_retry_at.is_not(None),
                    RecoveryTask.next_retry_at <= now,
                ),
            )
        )
        if hospital_id is not None:
            stmt = stmt.where(RecoveryTask.hospital_id == hospital_id)
        stmt = (
            stmt.order_by(RecoveryTask.next_retry_at.asc().nulls_first(), RecoveryTask.created_at.asc())
            .limit(batch_size)
            .with_for_update(skip_locked=True)
        )
        return list(session.execute(stmt).scalars().all())

    def lock_task_for_manual_claim(
        self,
        session: Session,
        *,
        hospital_id: uuid.UUID,
        task_id: uuid.UUID,
    ) -> RecoveryTask | None:
        return session.execute(
            select(RecoveryTask)
            .where(
                RecoveryTask.hospital_id == hospital_id,
                RecoveryTask.id == task_id,
            )
            .with_for_update()
        ).scalar_one_or_none()

    def fenced_update_task(
        self,
        session: Session,
        *,
        task_id: uuid.UUID,
        expected_attempt: int,
        values: dict[str, object],
    ) -> bool:
        """Update recovery task ONLY if this worker still holds the active fencing token."""
        stmt = (
            update(RecoveryTask)
            .where(
                RecoveryTask.id == task_id,
                RecoveryTask.resolution_status == "IN_PROGRESS",
                RecoveryTask.retry_count == expected_attempt,
            )
            .values(**values)
        )
        result = session.execute(stmt)
        return int(result.rowcount or 0) == 1

    def find_appointment_any_status(
        self,
        session: Session,
        *,
        hospital_id: uuid.UUID,
        appointment_id: uuid.UUID,
    ) -> Appointment | None:
        return session.execute(
            select(Appointment).where(
                Appointment.hospital_id == hospital_id,
                Appointment.id == appointment_id,
            )
        ).scalar_one_or_none()

    def find_audit_event_by_key(
        self,
        session: Session,
        *,
        hospital_id: uuid.UUID,
        idempotency_key: str,
        event_type: str,
    ) -> AuditEvent | None:
        return session.execute(
            select(AuditEvent).where(
                AuditEvent.hospital_id == hospital_id,
                AuditEvent.idempotency_key == idempotency_key,
                AuditEvent.event_type == event_type,
            )
        ).scalar_one_or_none()

    def find_active_handoff_for_action(
        self,
        session: Session,
        *,
        hospital_id: uuid.UUID,
        journey_id: uuid.UUID,
        action_intent_id: uuid.UUID,
    ) -> HandoffTask | None:
        marker = f"[action_intent:{action_intent_id}]"
        return session.execute(
            select(HandoffTask).where(
                HandoffTask.hospital_id == hospital_id,
                HandoffTask.journey_id == journey_id,
                HandoffTask.resolution_status.notin_(["RESOLVED", "CANCELLED"]),
                HandoffTask.summary.contains(marker),
            )
        ).scalar_one_or_none()

    def find_eligible_staff_owner(
        self,
        session: Session,
        *,
        hospital_id: uuid.UUID,
    ) -> StaffProfile | None:
        staff_list = list(
            session.execute(
                select(StaffProfile)
                .where(
                    StaffProfile.hospital_id == hospital_id,
                    StaffProfile.is_active.is_(True),
                    StaffProfile.on_duty.is_(True),
                    StaffProfile.role.in_(["SUPERVISOR", "COORDINATOR", "RECEPTIONIST"]),
                )
                .order_by(StaffProfile.created_at.asc())
            )
            .scalars()
            .all()
        )
        priority_order = {"SUPERVISOR": 0, "COORDINATOR": 1, "RECEPTIONIST": 2}
        staff_list.sort(key=lambda s: priority_order.get(s.role, 99))
        return staff_list[0] if staff_list else None

    def get_slot(
        self, session: Session, *, hospital_id: uuid.UUID, slot_id: uuid.UUID
    ) -> AppointmentSlot | None:
        return session.execute(
            select(AppointmentSlot).where(
                AppointmentSlot.hospital_id == hospital_id,
                AppointmentSlot.id == slot_id,
            )
        ).scalar_one_or_none()

    def add_audit_event(self, session: Session, event: AuditEvent) -> None:
        session.add(event)
