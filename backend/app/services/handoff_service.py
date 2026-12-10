"""Accountable human handoff lifecycle service (assignment, acknowledgement, resolution, SLA escalation)."""

from __future__ import annotations

from datetime import datetime, timedelta
import uuid

from sqlalchemy import and_, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.auth import AuthContext
from app.core.exceptions import (
    AppointmentStateError,
    CareLoopError,
    DatabaseUnavailableError,
    InvalidInputError,
    UnauthorizedError,
)
from app.db.base import utc_now
from app.db.exceptions import sanitize_db_error
from app.db.session import managed_transaction
from app.models import AuditEvent, HandoffTask, PatientJourney, StaffProfile
from app.repositories.recovery_repository import RecoveryRepository
from app.schemas.handoff import (
    HandoffAuditEntry,
    HandoffOverdueEscalationResponse,
    HandoffStaffListResponse,
    HandoffStaffOption,
    HandoffTaskDetail,
    HandoffTaskListResponse,
)

_TERMINAL_HANDOFF_STATUSES = frozenset({"RESOLVED", "CANCELLED"})


class HandoffNotFoundError(CareLoopError):
    status_code = 404
    error_code = "HANDOFF_NOT_FOUND"
    default_message = "Requested handoff task was not found."


class HandoffStateError(CareLoopError):
    status_code = 409
    error_code = "HANDOFF_STATE_INVALID"
    default_message = "The handoff task cannot transition in its current state."


def _is_overdue(h: HandoffTask, now: datetime) -> bool:
    return (
        h.resolution_status not in _TERMINAL_HANDOFF_STATUSES
        and h.acknowledged_at is None
        and h.escalation_deadline <= now
    )


def _to_detail(
    h: HandoffTask,
    *,
    staff: StaffProfile | None = None,
    audits: list[AuditEvent] | None = None,
    now: datetime | None = None,
) -> HandoffTaskDetail:
    cur_now = now or utc_now()
    return HandoffTaskDetail(
        id=h.id,
        hospital_id=h.hospital_id,
        journey_id=h.journey_id,
        patient_id=h.patient_id,
        department_id=h.department_id,
        escalation_reason=h.escalation_reason,
        summary=h.summary,
        priority=h.priority,
        queue_name=h.queue_name,
        assigned_staff_id=h.assigned_staff_id,
        assigned_staff_name=staff.full_name if staff else None,
        assigned_staff_role=staff.role if staff else None,
        assigned_at=h.assigned_at,
        acknowledged_at=h.acknowledged_at,
        resolution_status=h.resolution_status,
        escalation_deadline=h.escalation_deadline,
        is_overdue=_is_overdue(h, cur_now),
        resolved_at=h.resolved_at,
        resolution_notes=h.resolution_notes,
        created_at=h.created_at,
        updated_at=h.updated_at,
        audit_history=[
            HandoffAuditEntry(
                id=a.id,
                event_type=a.event_type,
                actor_type=a.actor_type,
                actor_id=a.actor_id,
                details=dict(a.details or {}),
                occurred_at=a.occurred_at,
            )
            for a in (audits or [])
        ],
    )


class HandoffService:
    """Tenant-isolated, row-locked accountable handoff queue and SLA escalation."""

    def __init__(self, recovery_repo: RecoveryRepository | None = None) -> None:
        self._repo = recovery_repo or RecoveryRepository()

    def _staff_map(
        self, session: Session, *, hospital_id: uuid.UUID, staff_ids: list[uuid.UUID]
    ) -> dict[uuid.UUID, StaffProfile]:
        if not staff_ids:
            return {}
        rows = (
            session.execute(
                select(StaffProfile).where(
                    StaffProfile.hospital_id == hospital_id,
                    StaffProfile.id.in_(staff_ids),
                )
            )
            .scalars()
            .all()
        )
        return {s.id: s for s in rows}

    def list_eligible_staff(
        self,
        session_factory: sessionmaker[Session],
        *,
        auth: AuthContext,
    ) -> HandoffStaffListResponse:
        auth.require_permission("handoff:read")
        try:
            with session_factory() as session:
                rows = (
                    session.execute(
                        select(StaffProfile)
                        .where(
                            StaffProfile.hospital_id == auth.hospital_id,
                            StaffProfile.is_active.is_(True),
                            StaffProfile.on_duty.is_(True),
                        )
                        .order_by(StaffProfile.role.asc(), StaffProfile.full_name.asc())
                    )
                    .scalars()
                    .all()
                )
                items = [
                    HandoffStaffOption(
                        id=r.id,
                        staff_code=r.staff_code,
                        full_name=r.full_name,
                        role=r.role,
                        on_duty=r.on_duty,
                    )
                    for r in rows
                ]
                return HandoffStaffListResponse(items=items, total=len(items))
        except SQLAlchemyError as exc:
            raise DatabaseUnavailableError(
                f"Unable to list hospital staff ({sanitize_db_error(exc).split(':')[0]})."
            ) from exc

    def list_handoffs(
        self,
        session_factory: sessionmaker[Session],
        *,
        auth: AuthContext,
        resolution_status: str | None = None,
        priority: str | None = None,
        queue_name: str | None = None,
        assigned_staff_id: uuid.UUID | None = None,
        overdue_only: bool = False,
        limit: int = 100,
    ) -> HandoffTaskListResponse:
        auth.require_permission("handoff:read")
        now = utc_now()
        try:
            with session_factory() as session:
                stmt = select(HandoffTask).where(
                    HandoffTask.hospital_id == auth.hospital_id
                )
                if resolution_status:
                    stmt = stmt.where(HandoffTask.resolution_status == resolution_status)
                if priority:
                    stmt = stmt.where(HandoffTask.priority == priority)
                if queue_name:
                    stmt = stmt.where(HandoffTask.queue_name == queue_name)
                if assigned_staff_id is not None:
                    stmt = stmt.where(HandoffTask.assigned_staff_id == assigned_staff_id)
                if overdue_only:
                    stmt = stmt.where(
                        HandoffTask.resolution_status.notin_(list(_TERMINAL_HANDOFF_STATUSES)),
                        HandoffTask.acknowledged_at.is_(None),
                        HandoffTask.escalation_deadline <= now,
                    )
                stmt = stmt.order_by(HandoffTask.escalation_deadline.asc()).limit(limit)
                tasks = list(session.execute(stmt).scalars().all())
                staff_ids = [t.assigned_staff_id for t in tasks if t.assigned_staff_id]
                staff_by_id = self._staff_map(
                    session, hospital_id=auth.hospital_id, staff_ids=staff_ids
                )
                items = [
                    _to_detail(
                        t,
                        staff=staff_by_id.get(t.assigned_staff_id)
                        if t.assigned_staff_id
                        else None,
                        now=now,
                    )
                    for t in tasks
                ]
                overdue_cnt = sum(1 for item in items if item.is_overdue)
                return HandoffTaskListResponse(
                    items=items, total=len(items), overdue_count=overdue_cnt
                )
        except SQLAlchemyError as exc:
            raise DatabaseUnavailableError(
                f"Unable to list handoff tasks ({sanitize_db_error(exc).split(':')[0]})."
            ) from exc

    def get_handoff(
        self,
        session_factory: sessionmaker[Session],
        *,
        auth: AuthContext,
        handoff_id: uuid.UUID,
    ) -> HandoffTaskDetail:
        auth.require_permission("handoff:read")
        now = utc_now()
        try:
            with session_factory() as session:
                task = session.get(HandoffTask, handoff_id)
                if task is None:
                    raise HandoffNotFoundError()
                auth.require_hospital(task.hospital_id)
                staff = (
                    session.get(StaffProfile, task.assigned_staff_id)
                    if task.assigned_staff_id
                    else None
                )
                audits = list(
                    session.execute(
                        select(AuditEvent)
                        .where(
                            AuditEvent.hospital_id == task.hospital_id,
                            or_(
                                and_(
                                    AuditEvent.entity_type == "handoff_task",
                                    AuditEvent.entity_id == task.id,
                                ),
                                and_(
                                    AuditEvent.journey_id == task.journey_id,
                                    AuditEvent.event_type.like("%HANDOFF%"),
                                ),
                            ),
                        )
                        .order_by(AuditEvent.occurred_at.asc())
                    )
                    .scalars()
                    .all()
                )
                return _to_detail(task, staff=staff, audits=audits, now=now)
        except (HandoffNotFoundError, UnauthorizedError):
            raise
        except SQLAlchemyError as exc:
            raise DatabaseUnavailableError(
                f"Unable to load handoff task ({sanitize_db_error(exc).split(':')[0]})."
            ) from exc

    def _authorize_handoff_mutation(
        self,
        session: Session,
        *,
        auth: AuthContext,
        handoff_id: uuid.UUID,
        error_message: str,
    ) -> HandoffTask:
        """Verify existence and staff ownership prior to FOR UPDATE lock (preserves 403 under RLS)."""
        existing = session.get(HandoffTask, handoff_id)
        if existing is None:
            raise HandoffNotFoundError()
        auth.require_hospital(existing.hospital_id)
        if (
            existing.assigned_staff_id is not None
            and existing.assigned_staff_id != auth.actor_id
            and auth.role not in {"SUPERVISOR", "COORDINATOR"}
        ):
            raise UnauthorizedError(error_message)

        locked = session.execute(
            select(HandoffTask)
            .where(HandoffTask.id == handoff_id)
            .with_for_update()
        ).scalar_one_or_none()
        if locked is None:
            raise UnauthorizedError(error_message)
        return locked

    def assign_handoff(
        self,
        session_factory: sessionmaker[Session],
        *,
        auth: AuthContext,
        handoff_id: uuid.UUID,
        staff_id: uuid.UUID,
        queue_name: str | None = None,
        note: str | None = None,
    ) -> HandoffTaskDetail:
        auth.require_permission("handoff:manage")
        if auth.actor_type != "STAFF":
            raise UnauthorizedError("Only hospital staff may assign handoff tasks.")
        now = utc_now()
        try:
            with session_factory() as session:
                with managed_transaction(session):
                    task = self._authorize_handoff_mutation(
                        session,
                        auth=auth,
                        handoff_id=handoff_id,
                        error_message="Only the assigned staff owner, a coordinator, or a supervisor may reassign this handoff.",
                    )
                    if task.resolution_status in _TERMINAL_HANDOFF_STATUSES:
                        raise HandoffStateError(
                            f"Cannot assign handoff in terminal status '{task.resolution_status}'."
                        )
                    if (
                        task.assigned_staff_id is None
                        and staff_id != auth.actor_id
                        and auth.role not in {"SUPERVISOR", "COORDINATOR"}
                    ):
                        raise UnauthorizedError(
                            "Only a coordinator or supervisor may assign an open handoff to another staff member."
                        )

                    target_staff = session.execute(
                        select(StaffProfile).where(
                            StaffProfile.id == staff_id,
                            StaffProfile.hospital_id == auth.hospital_id,
                            StaffProfile.is_active.is_(True),
                            StaffProfile.on_duty.is_(True),
                        )
                    ).scalar_one_or_none()
                    if target_staff is None:
                        raise InvalidInputError(
                            "Target staff member must be active, on duty, and belong to the same hospital."
                        )

                    prev_staff_id = task.assigned_staff_id
                    task.assigned_staff_id = target_staff.id
                    task.assigned_at = now
                    task.acknowledged_at = None  # Never claim new owner acknowledged
                    task.resolution_status = "ASSIGNED"
                    if queue_name:
                        task.queue_name = queue_name

                    self._repo.add_audit_event(
                        session,
                        AuditEvent(
                            hospital_id=task.hospital_id,
                            journey_id=task.journey_id,
                            actor_type=auth.actor_type,
                            actor_id=auth.actor_id,
                            event_type="HANDOFF_ASSIGNED",
                            entity_type="handoff_task",
                            entity_id=task.id,
                            details={
                                "previous_staff_id": str(prev_staff_id) if prev_staff_id else None,
                                "assigned_staff_id": str(target_staff.id),
                                "assigned_staff_role": target_staff.role,
                                "queue_name": task.queue_name,
                                "note": note,
                            },
                        ),
                    )
                    return _to_detail(task, staff=target_staff, now=now)
        except (HandoffNotFoundError, HandoffStateError, InvalidInputError, UnauthorizedError):
            raise
        except SQLAlchemyError as exc:
            raise DatabaseUnavailableError(
                f"Unable to assign handoff task ({sanitize_db_error(exc).split(':')[0]})."
            ) from exc

    def acknowledge_handoff(
        self,
        session_factory: sessionmaker[Session],
        *,
        auth: AuthContext,
        handoff_id: uuid.UUID,
        note: str | None = None,
    ) -> HandoffTaskDetail:
        auth.require_permission("handoff:manage")
        if auth.actor_type != "STAFF":
            raise UnauthorizedError("Only hospital staff may acknowledge handoff tasks.")
        now = utc_now()
        try:
            with session_factory() as session:
                with managed_transaction(session):
                    task = self._authorize_handoff_mutation(
                        session,
                        auth=auth,
                        handoff_id=handoff_id,
                        error_message="Only the assigned staff owner or a supervisor/coordinator may acknowledge this handoff.",
                    )
                    if task.resolution_status in _TERMINAL_HANDOFF_STATUSES:
                        raise HandoffStateError(
                            f"Cannot acknowledge handoff in status '{task.resolution_status}'."
                        )

                    if task.assigned_staff_id is None:
                        task.assigned_staff_id = auth.actor_id
                        task.assigned_at = now
                    elif (
                        task.assigned_staff_id != auth.actor_id
                        and auth.role not in {"SUPERVISOR", "COORDINATOR"}
                    ):
                        raise UnauthorizedError(
                            "Only the assigned staff owner or a supervisor/coordinator may acknowledge this handoff."
                        )

                    if task.acknowledged_at is None:
                        task.acknowledged_at = now
                    task.resolution_status = "ACKNOWLEDGED"

                    self._repo.add_audit_event(
                        session,
                        AuditEvent(
                            hospital_id=task.hospital_id,
                            journey_id=task.journey_id,
                            actor_type=auth.actor_type,
                            actor_id=auth.actor_id,
                            event_type="HANDOFF_ACKNOWLEDGED",
                            entity_type="handoff_task",
                            entity_id=task.id,
                            details={
                                "assigned_staff_id": str(task.assigned_staff_id),
                                "acknowledged_at": task.acknowledged_at.isoformat(),
                                "note": note,
                            },
                        ),
                    )
                    staff = session.get(StaffProfile, task.assigned_staff_id)
                    return _to_detail(task, staff=staff, now=now)
        except (HandoffNotFoundError, HandoffStateError, UnauthorizedError):
            raise
        except SQLAlchemyError as exc:
            raise DatabaseUnavailableError(
                f"Unable to acknowledge handoff task ({sanitize_db_error(exc).split(':')[0]})."
            ) from exc

    def resolve_handoff(
        self,
        session_factory: sessionmaker[Session],
        *,
        auth: AuthContext,
        handoff_id: uuid.UUID,
        resolution_notes: str,
    ) -> HandoffTaskDetail:
        auth.require_permission("handoff:manage")
        if auth.actor_type != "STAFF":
            raise UnauthorizedError("Only hospital staff may resolve handoff tasks.")
        now = utc_now()
        try:
            with session_factory() as session:
                with managed_transaction(session):
                    task = self._authorize_handoff_mutation(
                        session,
                        auth=auth,
                        handoff_id=handoff_id,
                        error_message="Only the assigned staff owner or a supervisor/coordinator may resolve this handoff.",
                    )
                    if task.resolution_status in _TERMINAL_HANDOFF_STATUSES:
                        raise HandoffStateError(
                            f"Handoff task is already in terminal status '{task.resolution_status}'."
                        )

                    if (
                        task.assigned_staff_id is not None
                        and task.assigned_staff_id != auth.actor_id
                        and auth.role not in {"SUPERVISOR", "COORDINATOR"}
                    ):
                        raise UnauthorizedError(
                            "Only the assigned staff owner or a supervisor/coordinator may resolve this handoff."
                        )
                    if task.acknowledged_at is None:
                        raise HandoffStateError(
                            "Handoff task must be explicitly acknowledged before resolution."
                        )

                    task.resolution_status = "RESOLVED"
                    task.resolved_at = now
                    task.resolution_notes = resolution_notes.strip()

                    journey = session.get(PatientJourney, task.journey_id)
                    if journey is not None and journey.hospital_id == task.hospital_id:
                        journey.requires_human_handoff = False
                        journey.last_activity_at = now

                    self._repo.add_audit_event(
                        session,
                        AuditEvent(
                            hospital_id=task.hospital_id,
                            journey_id=task.journey_id,
                            actor_type=auth.actor_type,
                            actor_id=auth.actor_id,
                            event_type="HANDOFF_RESOLVED",
                            entity_type="handoff_task",
                            entity_id=task.id,
                            details={
                                "assigned_staff_id": str(task.assigned_staff_id)
                                if task.assigned_staff_id
                                else None,
                                "resolved_at": now.isoformat(),
                                "resolution_notes": task.resolution_notes[:240],
                            },
                        ),
                    )
                    staff = (
                        session.get(StaffProfile, task.assigned_staff_id)
                        if task.assigned_staff_id
                        else None
                    )
                    return _to_detail(task, staff=staff, now=now)
        except (HandoffNotFoundError, HandoffStateError, UnauthorizedError):
            raise
        except SQLAlchemyError as exc:
            raise DatabaseUnavailableError(
                f"Unable to resolve handoff task ({sanitize_db_error(exc).split(':')[0]})."
            ) from exc

    def _find_eligible_supervisor(
        self, session: Session, *, hospital_id: uuid.UUID
    ) -> StaffProfile | None:
        return session.execute(
            select(StaffProfile)
            .where(
                StaffProfile.hospital_id == hospital_id,
                StaffProfile.is_active.is_(True),
                StaffProfile.on_duty.is_(True),
                StaffProfile.role == "SUPERVISOR",
            )
            .order_by(StaffProfile.created_at.asc())
            .limit(1)
        ).scalar_one_or_none()

    def escalate_overdue_handoffs(
        self,
        session_factory: sessionmaker[Session],
        *,
        hospital_id: uuid.UUID | None = None,
        actor_type: str = "RECOVERY_WORKER",
        actor_id: uuid.UUID | None = None,
        batch_size: int = 25,
    ) -> HandoffOverdueEscalationResponse:
        """Identify overdue unacknowledged handoffs and escalate safely to an eligible supervisor."""
        now = utc_now()
        escalated: list[HandoffTaskDetail] = []
        try:
            with session_factory() as session:
                with managed_transaction(session):
                    stmt = (
                        select(HandoffTask)
                        .where(
                            HandoffTask.resolution_status.in_(["OPEN", "ASSIGNED"]),
                            HandoffTask.acknowledged_at.is_(None),
                            HandoffTask.escalation_deadline <= now,
                        )
                        .order_by(HandoffTask.escalation_deadline.asc())
                        .limit(batch_size)
                        .with_for_update(skip_locked=True)
                    )
                    if hospital_id is not None:
                        stmt = stmt.where(HandoffTask.hospital_id == hospital_id)

                    overdue_rows = list(session.execute(stmt).scalars().all())
                    sup_cache: dict[uuid.UUID, StaffProfile | None] = {}

                    for task in overdue_rows:
                        if task.hospital_id not in sup_cache:
                            sup_cache[task.hospital_id] = self._find_eligible_supervisor(
                                session, hospital_id=task.hospital_id
                            )
                        supervisor = sup_cache[task.hospital_id]
                        if supervisor is None:
                            supervisor = self._repo.find_eligible_staff_owner(
                                session, hospital_id=task.hospital_id
                            )
                        prev_owner = task.assigned_staff_id
                        task.resolution_status = "ESCALATED"
                        task.priority = "URGENT"
                        task.queue_name = "SUPERVISOR_ESCALATION_QUEUE"
                        if supervisor is not None:
                            task.assigned_staff_id = supervisor.id
                            task.assigned_at = now
                        task.acknowledged_at = None
                        task.escalation_deadline = now + timedelta(minutes=15)

                        self._repo.add_audit_event(
                            session,
                            AuditEvent(
                                hospital_id=task.hospital_id,
                                journey_id=task.journey_id,
                                actor_type=actor_type,
                                actor_id=actor_id,
                                event_type="HANDOFF_OVERDUE_ESCALATED",
                                entity_type="handoff_task",
                                entity_id=task.id,
                                details={
                                    "previous_staff_id": str(prev_owner) if prev_owner else None,
                                    "escalated_to_staff_id": str(supervisor.id)
                                    if supervisor
                                    else None,
                                    "escalated_to_role": supervisor.role if supervisor else None,
                                    "queue_name": task.queue_name,
                                },
                            ),
                        )
                        escalated.append(_to_detail(task, staff=supervisor, now=now))
            return HandoffOverdueEscalationResponse(
                escalated_count=len(escalated), escalated_tasks=escalated
            )
        except SQLAlchemyError as exc:
            raise DatabaseUnavailableError(
                f"Unable to escalate overdue handoffs ({sanitize_db_error(exc).split(':')[0]})."
            ) from exc
