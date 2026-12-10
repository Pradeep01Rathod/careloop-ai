"""Patient journeys, verified action intents, recovery ledger, handoffs, and audit events."""

from datetime import datetime
import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin, utc_now

JOURNEY_CHANNELS = ("VOICE", "CHAT", "WEB", "DESK")
JOURNEY_STATES = (
    "STARTED",
    "IDENTITY_PENDING",
    "IDENTITY_VERIFIED",
    "CONSENT_PENDING",
    "INTENT_CAPTURED",
    "AWAITING_CONFIRMATION",
    "COMMIT_PENDING",
    "COMMIT_UNKNOWN",
    "VERIFIED_BOOKING",
    "RESCHEDULED",
    "CANCELLED",
    "URGENT_ESCALATION",
    "HUMAN_HANDOFF",
    "COMPLETED",
    "FAILED",
)
URGENCY_LEVELS = ("ROUTINE", "PRIORITY", "URGENT", "EMERGENCY")

ACTION_TYPES = (
    "BOOK_APPOINTMENT",
    "RESCHEDULE_APPOINTMENT",
    "CANCEL_APPOINTMENT",
    "RECORD_CONSENT",
    "CREATE_HANDOFF",
)
ACTION_EXECUTION_STATUSES = (
    "PENDING",
    "IN_PROGRESS",
    "COMMIT_UNKNOWN",
    "VERIFIED_COMMITTED",
    "FAILED",
    "RECONCILED",
    "CANCELLED",
)

RECOVERY_FAILURE_CATEGORIES = (
    "PROCESS_CRASH",
    "DB_TIMEOUT",
    "COMMIT_UNKNOWN",
    "PROVIDER_FAILURE",
    "NETWORK_ERROR",
    "CONTENTION",
    "UNKNOWN",
)
RECOVERY_RESOLUTION_STATUSES = (
    "PENDING",
    "IN_PROGRESS",
    "RECONCILED",
    "EXHAUSTED",
    "ESCALATED_TO_HANDOFF",
    "CANCELLED",
)

HANDOFF_PRIORITIES = ("LOW", "MEDIUM", "HIGH", "URGENT")
HANDOFF_RESOLUTION_STATUSES = (
    "OPEN",
    "ASSIGNED",
    "ACKNOWLEDGED",
    "IN_PROGRESS",
    "RESOLVED",
    "ESCALATED",
    "CANCELLED",
)

AUDIT_ACTOR_TYPES = (
    "SYSTEM",
    "PATIENT",
    "STAFF",
    "AI_ORCHESTRATOR",
    "RECOVERY_WORKER",
)


class PatientJourney(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Persistent workflow state machine record for a single patient interaction."""

    __tablename__ = "patient_journeys"
    __table_args__ = (
        ForeignKeyConstraint(
            ["hospital_id", "patient_id"],
            ["patients.hospital_id", "patients.id"],
            name="fk_patient_journeys_hospital_patient",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("hospital_id", "id", name="uq_patient_journeys_hospital_id_id"),
        CheckConstraint(f"channel IN {JOURNEY_CHANNELS}", name="channel_valid"),
        CheckConstraint(f"current_state IN {JOURNEY_STATES}", name="current_state_valid"),
        CheckConstraint(
            f"(previous_state IS NULL) OR (previous_state IN {JOURNEY_STATES})",
            name="previous_state_valid",
        ),
        CheckConstraint(f"urgency_level IN {URGENCY_LEVELS}", name="urgency_level_valid"),
        Index(
            "ix_patient_journeys_hospital_state",
            "hospital_id",
            "current_state",
            "last_activity_at",
        ),
    )

    hospital_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("hospitals.id", ondelete="RESTRICT"),
        nullable=False,
    )
    patient_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    channel: Mapped[str] = mapped_column(
        String(24), nullable=False, default="VOICE", server_default=text("'VOICE'")
    )
    current_state: Mapped[str] = mapped_column(
        String(48), nullable=False, default="STARTED", server_default=text("'STARTED'")
    )
    previous_state: Mapped[str | None] = mapped_column(String(48), nullable=True)
    intent_type: Mapped[str | None] = mapped_column(String(48), nullable=True)
    language: Mapped[str] = mapped_column(
        String(16), nullable=False, default="en", server_default=text("'en'")
    )
    urgency_level: Mapped[str] = mapped_column(
        String(16), nullable=False, default="ROUTINE", server_default=text("'ROUTINE'")
    )
    requires_human_handoff: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    checkpoint_data: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    external_session_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, server_default=text("now()")
    )
    last_activity_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, server_default=text("now()")
    )
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ActionIntent(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Idempotent mutation ledger with request fingerprint and commit verification."""

    __tablename__ = "action_intents"
    __table_args__ = (
        ForeignKeyConstraint(
            ["hospital_id", "journey_id"],
            ["patient_journeys.hospital_id", "patient_journeys.id"],
            name="fk_action_intents_hospital_journey",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["hospital_id", "patient_id"],
            ["patients.hospital_id", "patients.id"],
            name="fk_action_intents_hospital_patient",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "hospital_id",
            "idempotency_key",
            name="uq_action_intents_hospital_idempotency_key",
        ),
        UniqueConstraint("hospital_id", "id", name="uq_action_intents_hospital_id_id"),
        CheckConstraint(f"action_type IN {ACTION_TYPES}", name="action_type_valid"),
        CheckConstraint(
            f"execution_status IN {ACTION_EXECUTION_STATUSES}",
            name="execution_status_valid",
        ),
        CheckConstraint(
            "char_length(trim(idempotency_key)) > 0", name="idempotency_key_nonempty"
        ),
        CheckConstraint(
            "char_length(trim(request_fingerprint)) > 0",
            name="request_fingerprint_nonempty",
        ),
        Index(
            "ix_action_intents_hospital_status",
            "hospital_id",
            "execution_status",
            "updated_at",
        ),
    )

    hospital_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("hospitals.id", ondelete="RESTRICT"),
        nullable=False,
    )
    journey_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    patient_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    action_type: Mapped[str] = mapped_column(String(48), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(128), nullable=False)
    execution_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="PENDING", server_default=text("'PENDING'")
    )
    payload: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    result_entity_type: Mapped[str | None] = mapped_column(String(48), nullable=True)
    result_entity_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True
    )
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)


class RecoveryTask(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Persistent recovery ledger entry for crashes, timeouts, and unknown commits."""

    __tablename__ = "recovery_tasks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["hospital_id", "journey_id"],
            ["patient_journeys.hospital_id", "patient_journeys.id"],
            name="fk_recovery_tasks_hospital_journey",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["hospital_id", "action_intent_id"],
            ["action_intents.hospital_id", "action_intents.id"],
            name="fk_recovery_tasks_hospital_action_intent",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "hospital_id",
            "idempotency_key",
            name="uq_recovery_tasks_hospital_idempotency_key",
        ),
        CheckConstraint(f"workflow_state IN {JOURNEY_STATES}", name="workflow_state_valid"),
        CheckConstraint(
            f"action_execution_status IN {ACTION_EXECUTION_STATUSES}",
            name="action_execution_status_valid",
        ),
        CheckConstraint(
            f"failure_category IN {RECOVERY_FAILURE_CATEGORIES}",
            name="failure_category_valid",
        ),
        CheckConstraint(
            f"resolution_status IN {RECOVERY_RESOLUTION_STATUSES}",
            name="resolution_status_valid",
        ),
        CheckConstraint("retry_count >= 0", name="retry_count_nonnegative"),
        CheckConstraint("max_retries >= 1", name="max_retries_positive"),
        CheckConstraint(
            "char_length(trim(idempotency_key)) > 0", name="idempotency_key_nonempty"
        ),
        Index(
            "ix_recovery_tasks_due",
            "hospital_id",
            "resolution_status",
            "next_retry_at",
        ),
    )

    hospital_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("hospitals.id", ondelete="RESTRICT"),
        nullable=False,
    )
    journey_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    action_intent_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True
    )
    workflow_state: Mapped[str] = mapped_column(String(48), nullable=False)
    action_execution_status: Mapped[str] = mapped_column(String(32), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    retry_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    max_retries: Mapped[int] = mapped_column(
        Integer, nullable=False, default=5, server_default=text("5")
    )
    failure_category: Mapped[str] = mapped_column(String(48), nullable=False)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolution_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="PENDING", server_default=text("'PENDING'")
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_attempted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class HandoffTask(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Accountable human handoff task with ownership, acknowledgement, and SLA deadline."""

    __tablename__ = "handoff_tasks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["hospital_id", "journey_id"],
            ["patient_journeys.hospital_id", "patient_journeys.id"],
            name="fk_handoff_tasks_hospital_journey",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["hospital_id", "patient_id"],
            ["patients.hospital_id", "patients.id"],
            name="fk_handoff_tasks_hospital_patient",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["hospital_id", "department_id"],
            ["departments.hospital_id", "departments.id"],
            name="fk_handoff_tasks_hospital_department",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["hospital_id", "assigned_staff_id"],
            ["staff_profiles.hospital_id", "staff_profiles.id"],
            name="fk_handoff_tasks_hospital_staff",
            ondelete="RESTRICT",
        ),
        CheckConstraint(f"priority IN {HANDOFF_PRIORITIES}", name="priority_valid"),
        CheckConstraint(
            f"resolution_status IN {HANDOFF_RESOLUTION_STATUSES}",
            name="resolution_status_valid",
        ),
        CheckConstraint(
            "(assigned_staff_id IS NOT NULL) OR (assigned_at IS NULL)",
            name="assigned_at_requires_staff",
        ),
        CheckConstraint(
            "(assigned_staff_id IS NOT NULL) OR (acknowledged_at IS NULL)",
            name="acknowledged_at_requires_staff",
        ),
        Index(
            "ix_handoff_tasks_queue_sla",
            "hospital_id",
            "resolution_status",
            "priority",
            "escalation_deadline",
        ),
    )

    hospital_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("hospitals.id", ondelete="RESTRICT"),
        nullable=False,
    )
    journey_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    patient_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    department_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    escalation_reason: Mapped[str] = mapped_column(String(128), nullable=False)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    priority: Mapped[str] = mapped_column(
        String(16), nullable=False, default="MEDIUM", server_default=text("'MEDIUM'")
    )
    queue_name: Mapped[str] = mapped_column(
        String(64), nullable=False, default="RECEPTION_DESK", server_default=text("'RECEPTION_DESK'")
    )
    assigned_staff_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True
    )
    assigned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    acknowledged_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    resolution_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="OPEN", server_default=text("'OPEN'")
    )
    escalation_deadline: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolution_notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class AuditEvent(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Append-only operational audit trail scoped to a hospital tenant."""

    __tablename__ = "audit_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["hospital_id", "journey_id"],
            ["patient_journeys.hospital_id", "patient_journeys.id"],
            name="fk_audit_events_hospital_journey",
            ondelete="RESTRICT",
        ),
        CheckConstraint(f"actor_type IN {AUDIT_ACTOR_TYPES}", name="actor_type_valid"),
        Index("ix_audit_events_hospital_occurred", "hospital_id", "occurred_at"),
        Index("ix_audit_events_entity", "hospital_id", "entity_type", "entity_id"),
    )

    hospital_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("hospitals.id", ondelete="RESTRICT"),
        nullable=False,
    )
    journey_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    actor_type: Mapped[str] = mapped_column(String(32), nullable=False)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(48), nullable=False)
    entity_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    details: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, server_default=text("now()")
    )
