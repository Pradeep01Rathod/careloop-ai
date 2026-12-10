"""Phase 2 core multi-tenant schema, constraints, recovery ledger, and pgvector.

Revision ID: 0001_phase2_core_schema
Revises: None
Create Date: 2026-12-08
"""

from typing import Sequence, Union

from alembic import op
from pgvector.sqlalchemy import Vector
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0001_phase2_core_schema"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ALL_TABLES = (
    "hospitals",
    "departments",
    "doctors",
    "staff_profiles",
    "patients",
    "patient_consents",
    "appointment_slots",
    "patient_journeys",
    "appointments",
    "action_intents",
    "recovery_tasks",
    "handoff_tasks",
    "audit_events",
    "knowledge_documents",
    "knowledge_chunks",
)


def upgrade() -> None:
    """Create pgvector extension (if absent) and all 15 Phase 2 CareLoop tables."""
    op.execute(sa.text("CREATE EXTENSION IF NOT EXISTS vector"))

    # 1. hospitals
    op.create_table(
        "hospitals",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column(
            "timezone",
            sa.String(length=64),
            server_default=sa.text("'Asia/Kolkata'"),
            nullable=False,
        ),
        sa.Column("phone", sa.String(length=32), nullable=True),
        sa.Column("address", sa.Text(), nullable=True),
        sa.Column(
            "is_synthetic",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "is_active",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "settings_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("char_length(trim(code)) > 0", name=op.f("ck_hospitals_code_nonempty")),
        sa.CheckConstraint("char_length(trim(name)) > 0", name=op.f("ck_hospitals_name_nonempty")),
        sa.CheckConstraint(
            "char_length(trim(timezone)) > 0", name=op.f("ck_hospitals_timezone_nonempty")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_hospitals")),
        sa.UniqueConstraint("code", name="uq_hospitals_code"),
    )

    # 2. departments
    op.create_table(
        "departments",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("hospital_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("floor_location", sa.String(length=64), nullable=True),
        sa.Column(
            "is_active",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "char_length(trim(code)) > 0", name=op.f("ck_departments_code_nonempty")
        ),
        sa.CheckConstraint(
            "char_length(trim(name)) > 0", name=op.f("ck_departments_name_nonempty")
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id"],
            ["hospitals.id"],
            name=op.f("fk_departments_hospital_id_hospitals"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_departments")),
        sa.UniqueConstraint("hospital_id", "code", name="uq_departments_hospital_code"),
        sa.UniqueConstraint("hospital_id", "id", name="uq_departments_hospital_id_id"),
    )
    op.create_index(
        "ix_departments_hospital_active", "departments", ["hospital_id", "is_active"], unique=False
    )

    # 3. doctors
    op.create_table(
        "doctors",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("hospital_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("department_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("employee_code", sa.String(length=64), nullable=False),
        sa.Column("full_name", sa.String(length=160), nullable=False),
        sa.Column("specialization", sa.String(length=160), nullable=False),
        sa.Column("qualification", sa.String(length=160), nullable=True),
        sa.Column(
            "consultation_duration_minutes",
            sa.Integer(),
            server_default=sa.text("20"),
            nullable=False,
        ),
        sa.Column(
            "languages_spoken",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[\"en\"]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "is_active",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "consultation_duration_minutes BETWEEN 5 AND 180",
            name=op.f("ck_doctors_consultation_duration_range"),
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id", "department_id"],
            ["departments.hospital_id", "departments.id"],
            name="fk_doctors_hospital_department",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id"],
            ["hospitals.id"],
            name=op.f("fk_doctors_hospital_id_hospitals"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_doctors")),
        sa.UniqueConstraint("hospital_id", "employee_code", name="uq_doctors_hospital_emp_code"),
        sa.UniqueConstraint("hospital_id", "id", name="uq_doctors_hospital_id_id"),
    )
    op.create_index(
        "ix_doctors_hospital_dept_active",
        "doctors",
        ["hospital_id", "department_id", "is_active"],
        unique=False,
    )

    # 4. staff_profiles
    op.create_table(
        "staff_profiles",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("hospital_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("department_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("staff_code", sa.String(length=64), nullable=False),
        sa.Column("full_name", sa.String(length=160), nullable=False),
        sa.Column("role", sa.String(length=48), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=True),
        sa.Column("phone", sa.String(length=32), nullable=True),
        sa.Column(
            "on_duty",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "is_active",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "role IN ('RECEPTIONIST', 'COORDINATOR', 'NURSE_TRIAGE', 'SUPERVISOR', 'BILLING_DESK')",
            name=op.f("ck_staff_profiles_role_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id", "department_id"],
            ["departments.hospital_id", "departments.id"],
            name="fk_staff_profiles_hospital_department",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id"],
            ["hospitals.id"],
            name=op.f("fk_staff_profiles_hospital_id_hospitals"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_staff_profiles")),
        sa.UniqueConstraint("hospital_id", "id", name="uq_staff_profiles_hospital_id_id"),
        sa.UniqueConstraint("hospital_id", "staff_code", name="uq_staff_profiles_hospital_code"),
    )
    op.create_index(
        "ix_staff_profiles_hospital_duty",
        "staff_profiles",
        ["hospital_id", "on_duty", "is_active"],
        unique=False,
    )

    # 5. patients
    op.create_table(
        "patients",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("hospital_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("mrn", sa.String(length=64), nullable=False),
        sa.Column("full_name", sa.String(length=160), nullable=False),
        sa.Column("phone", sa.String(length=32), nullable=False),
        sa.Column("date_of_birth", sa.Date(), nullable=True),
        sa.Column("gender", sa.String(length=32), nullable=True),
        sa.Column(
            "preferred_language",
            sa.String(length=16),
            server_default=sa.text("'en'"),
            nullable=False,
        ),
        sa.Column(
            "is_synthetic",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "is_active",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "char_length(trim(full_name)) > 0", name=op.f("ck_patients_full_name_nonempty")
        ),
        sa.CheckConstraint("char_length(trim(mrn)) > 0", name=op.f("ck_patients_mrn_nonempty")),
        sa.CheckConstraint(
            "char_length(trim(phone)) > 0", name=op.f("ck_patients_phone_nonempty")
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id"],
            ["hospitals.id"],
            name=op.f("fk_patients_hospital_id_hospitals"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_patients")),
        sa.UniqueConstraint("hospital_id", "id", name="uq_patients_hospital_id_id"),
        sa.UniqueConstraint("hospital_id", "mrn", name="uq_patients_hospital_mrn"),
        sa.UniqueConstraint("hospital_id", "phone", name="uq_patients_hospital_phone"),
    )
    op.create_index(
        "ix_patients_hospital_name", "patients", ["hospital_id", "full_name"], unique=False
    )

    # 6. patient_consents
    op.create_table(
        "patient_consents",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("hospital_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("patient_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("consent_type", sa.String(length=48), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("policy_version", sa.String(length=32), nullable=False),
        sa.Column(
            "channel",
            sa.String(length=24),
            server_default=sa.text("'VOICE'"),
            nullable=False,
        ),
        sa.Column("granted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("evidence_ref", sa.String(length=128), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "channel IN ('VOICE', 'WEB', 'DESK')",
            name=op.f("ck_patient_consents_channel_valid"),
        ),
        sa.CheckConstraint(
            "consent_type IN ('VOICE_RECORDING', 'APPOINTMENT_ORCHESTRATION', 'DATA_PROCESSING', 'SMS_REMINDER')",
            name=op.f("ck_patient_consents_consent_type_valid"),
        ),
        sa.CheckConstraint(
            "(status <> 'GRANTED') OR (granted_at IS NOT NULL)",
            name=op.f("ck_patient_consents_granted_at_required_when_granted"),
        ),
        sa.CheckConstraint(
            "(status <> 'REVOKED') OR (revoked_at IS NOT NULL)",
            name=op.f("ck_patient_consents_revoked_at_required_when_revoked"),
        ),
        sa.CheckConstraint(
            "status IN ('GRANTED', 'REVOKED', 'EXPIRED', 'PENDING')",
            name=op.f("ck_patient_consents_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id", "patient_id"],
            ["patients.hospital_id", "patients.id"],
            name="fk_patient_consents_hospital_patient",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id"],
            ["hospitals.id"],
            name=op.f("fk_patient_consents_hospital_id_hospitals"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_patient_consents")),
    )
    op.create_index(
        "ix_patient_consents_lookup",
        "patient_consents",
        ["hospital_id", "patient_id", "consent_type", "status"],
        unique=False,
    )

    # 7. appointment_slots
    op.create_table(
        "appointment_slots",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("hospital_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("department_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("doctor_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("slot_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("slot_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "status",
            sa.String(length=24),
            server_default=sa.text("'AVAILABLE'"),
            nullable=False,
        ),
        sa.Column("hold_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "slot_end > slot_start", name=op.f("ck_appointment_slots_slot_end_after_start")
        ),
        sa.CheckConstraint(
            "status IN ('AVAILABLE', 'HELD', 'BOOKED', 'BLOCKED', 'CANCELLED')",
            name=op.f("ck_appointment_slots_status_valid"),
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_appointment_slots_version_positive")),
        sa.ForeignKeyConstraint(
            ["hospital_id", "department_id"],
            ["departments.hospital_id", "departments.id"],
            name="fk_appointment_slots_hospital_department",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id", "doctor_id"],
            ["doctors.hospital_id", "doctors.id"],
            name="fk_appointment_slots_hospital_doctor",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id"],
            ["hospitals.id"],
            name=op.f("fk_appointment_slots_hospital_id_hospitals"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_appointment_slots")),
        sa.UniqueConstraint(
            "hospital_id",
            "doctor_id",
            "slot_start",
            name="uq_appointment_slots_hospital_doctor_start",
        ),
        sa.UniqueConstraint("hospital_id", "id", name="uq_appointment_slots_hospital_id_id"),
    )
    op.create_index(
        "ix_appointment_slots_availability",
        "appointment_slots",
        ["hospital_id", "department_id", "doctor_id", "status", "slot_start"],
        unique=False,
    )

    # 8. patient_journeys
    op.create_table(
        "patient_journeys",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("hospital_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("patient_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "channel",
            sa.String(length=24),
            server_default=sa.text("'VOICE'"),
            nullable=False,
        ),
        sa.Column(
            "current_state",
            sa.String(length=48),
            server_default=sa.text("'STARTED'"),
            nullable=False,
        ),
        sa.Column("previous_state", sa.String(length=48), nullable=True),
        sa.Column("intent_type", sa.String(length=48), nullable=True),
        sa.Column(
            "language",
            sa.String(length=16),
            server_default=sa.text("'en'"),
            nullable=False,
        ),
        sa.Column(
            "urgency_level",
            sa.String(length=16),
            server_default=sa.text("'ROUTINE'"),
            nullable=False,
        ),
        sa.Column(
            "requires_human_handoff",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "checkpoint_data",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("external_session_id", sa.String(length=128), nullable=True),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "last_activity_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "channel IN ('VOICE', 'CHAT', 'WEB', 'DESK')",
            name=op.f("ck_patient_journeys_channel_valid"),
        ),
        sa.CheckConstraint(
            "current_state IN ('STARTED', 'IDENTITY_PENDING', 'IDENTITY_VERIFIED', 'CONSENT_PENDING', 'INTENT_CAPTURED', 'AWAITING_CONFIRMATION', 'COMMIT_PENDING', 'COMMIT_UNKNOWN', 'VERIFIED_BOOKING', 'RESCHEDULED', 'CANCELLED', 'URGENT_ESCALATION', 'HUMAN_HANDOFF', 'COMPLETED', 'FAILED')",
            name=op.f("ck_patient_journeys_current_state_valid"),
        ),
        sa.CheckConstraint(
            "(previous_state IS NULL) OR (previous_state IN ('STARTED', 'IDENTITY_PENDING', 'IDENTITY_VERIFIED', 'CONSENT_PENDING', 'INTENT_CAPTURED', 'AWAITING_CONFIRMATION', 'COMMIT_PENDING', 'COMMIT_UNKNOWN', 'VERIFIED_BOOKING', 'RESCHEDULED', 'CANCELLED', 'URGENT_ESCALATION', 'HUMAN_HANDOFF', 'COMPLETED', 'FAILED'))",
            name=op.f("ck_patient_journeys_previous_state_valid"),
        ),
        sa.CheckConstraint(
            "urgency_level IN ('ROUTINE', 'PRIORITY', 'URGENT', 'EMERGENCY')",
            name=op.f("ck_patient_journeys_urgency_level_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id", "patient_id"],
            ["patients.hospital_id", "patients.id"],
            name="fk_patient_journeys_hospital_patient",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id"],
            ["hospitals.id"],
            name=op.f("fk_patient_journeys_hospital_id_hospitals"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_patient_journeys")),
        sa.UniqueConstraint("hospital_id", "id", name="uq_patient_journeys_hospital_id_id"),
    )
    op.create_index(
        "ix_patient_journeys_hospital_state",
        "patient_journeys",
        ["hospital_id", "current_state", "last_activity_at"],
        unique=False,
    )

    # 9. appointments
    op.create_table(
        "appointments",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("hospital_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("patient_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("department_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("doctor_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("slot_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("journey_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("rescheduled_from_appointment_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("booking_reference", sa.String(length=32), nullable=False),
        sa.Column(
            "status",
            sa.String(length=24),
            server_default=sa.text("'CONFIRMED'"),
            nullable=False,
        ),
        sa.Column("reason_for_visit", sa.Text(), nullable=True),
        sa.Column(
            "booked_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancellation_reason", sa.Text(), nullable=True),
        sa.Column("cancelled_by_type", sa.String(length=24), nullable=True),
        sa.Column("cancelled_by_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(status <> 'CANCELLED') OR (cancelled_at IS NOT NULL)",
            name=op.f("ck_appointments_cancelled_at_required_when_cancelled"),
        ),
        sa.CheckConstraint(
            "(cancelled_by_type IS NULL) OR (cancelled_by_type IN ('PATIENT', 'STAFF', 'SYSTEM'))",
            name=op.f("ck_appointments_cancelled_by_type_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('CONFIRMED', 'RESCHEDULED', 'CANCELLED', 'COMPLETED', 'NO_SHOW')",
            name=op.f("ck_appointments_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id", "department_id"],
            ["departments.hospital_id", "departments.id"],
            name="fk_appointments_hospital_department",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id", "doctor_id"],
            ["doctors.hospital_id", "doctors.id"],
            name="fk_appointments_hospital_doctor",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id", "journey_id"],
            ["patient_journeys.hospital_id", "patient_journeys.id"],
            name="fk_appointments_hospital_journey",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id", "patient_id"],
            ["patients.hospital_id", "patients.id"],
            name="fk_appointments_hospital_patient",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id", "slot_id"],
            ["appointment_slots.hospital_id", "appointment_slots.id"],
            name="fk_appointments_hospital_slot",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id", "rescheduled_from_appointment_id"],
            ["appointments.hospital_id", "appointments.id"],
            name="fk_appointments_rescheduled_from",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id"],
            ["hospitals.id"],
            name=op.f("fk_appointments_hospital_id_hospitals"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_appointments")),
        sa.UniqueConstraint(
            "hospital_id", "booking_reference", name="uq_appointments_hospital_booking_ref"
        ),
        sa.UniqueConstraint("hospital_id", "id", name="uq_appointments_hospital_id_id"),
    )
    op.create_index(
        "ix_appointments_hospital_patient_status",
        "appointments",
        ["hospital_id", "patient_id", "status"],
        unique=False,
    )
    op.create_index(
        "uq_appointments_active_patient_doctor",
        "appointments",
        ["hospital_id", "patient_id", "doctor_id"],
        unique=True,
        postgresql_where=sa.text("status = 'CONFIRMED'"),
    )
    op.create_index(
        "uq_appointments_active_slot",
        "appointments",
        ["hospital_id", "slot_id"],
        unique=True,
        postgresql_where=sa.text("status = 'CONFIRMED'"),
    )

    # 10. action_intents
    op.create_table(
        "action_intents",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("hospital_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("journey_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("patient_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("action_type", sa.String(length=48), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("request_fingerprint", sa.String(length=128), nullable=False),
        sa.Column(
            "execution_status",
            sa.String(length=32),
            server_default=sa.text("'PENDING'"),
            nullable=False,
        ),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("result_entity_type", sa.String(length=48), nullable=True),
        sa.Column("result_entity_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_detail", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "action_type IN ('BOOK_APPOINTMENT', 'RESCHEDULE_APPOINTMENT', 'CANCEL_APPOINTMENT', 'RECORD_CONSENT', 'CREATE_HANDOFF')",
            name=op.f("ck_action_intents_action_type_valid"),
        ),
        sa.CheckConstraint(
            "execution_status IN ('PENDING', 'IN_PROGRESS', 'COMMIT_UNKNOWN', 'VERIFIED_COMMITTED', 'FAILED', 'RECONCILED', 'CANCELLED')",
            name=op.f("ck_action_intents_execution_status_valid"),
        ),
        sa.CheckConstraint(
            "char_length(trim(idempotency_key)) > 0",
            name=op.f("ck_action_intents_idempotency_key_nonempty"),
        ),
        sa.CheckConstraint(
            "char_length(trim(request_fingerprint)) > 0",
            name=op.f("ck_action_intents_request_fingerprint_nonempty"),
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id", "journey_id"],
            ["patient_journeys.hospital_id", "patient_journeys.id"],
            name="fk_action_intents_hospital_journey",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id", "patient_id"],
            ["patients.hospital_id", "patients.id"],
            name="fk_action_intents_hospital_patient",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id"],
            ["hospitals.id"],
            name=op.f("fk_action_intents_hospital_id_hospitals"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_action_intents")),
        sa.UniqueConstraint("hospital_id", "id", name="uq_action_intents_hospital_id_id"),
        sa.UniqueConstraint(
            "hospital_id",
            "idempotency_key",
            name="uq_action_intents_hospital_idempotency_key",
        ),
    )
    op.create_index(
        "ix_action_intents_hospital_status",
        "action_intents",
        ["hospital_id", "execution_status", "updated_at"],
        unique=False,
    )

    # 11. recovery_tasks
    op.create_table(
        "recovery_tasks",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("hospital_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("journey_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("action_intent_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("workflow_state", sa.String(length=48), nullable=False),
        sa.Column("action_execution_status", sa.String(length=32), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("retry_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("max_retries", sa.Integer(), server_default=sa.text("5"), nullable=False),
        sa.Column("failure_category", sa.String(length=48), nullable=False),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "resolution_status",
            sa.String(length=32),
            server_default=sa.text("'PENDING'"),
            nullable=False,
        ),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("last_attempted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "action_execution_status IN ('PENDING', 'IN_PROGRESS', 'COMMIT_UNKNOWN', 'VERIFIED_COMMITTED', 'FAILED', 'RECONCILED', 'CANCELLED')",
            name=op.f("ck_recovery_tasks_action_execution_status_valid"),
        ),
        sa.CheckConstraint(
            "failure_category IN ('PROCESS_CRASH', 'DB_TIMEOUT', 'COMMIT_UNKNOWN', 'PROVIDER_FAILURE', 'NETWORK_ERROR', 'CONTENTION', 'UNKNOWN')",
            name=op.f("ck_recovery_tasks_failure_category_valid"),
        ),
        sa.CheckConstraint(
            "char_length(trim(idempotency_key)) > 0",
            name=op.f("ck_recovery_tasks_idempotency_key_nonempty"),
        ),
        sa.CheckConstraint(
            "max_retries >= 1", name=op.f("ck_recovery_tasks_max_retries_positive")
        ),
        sa.CheckConstraint(
            "resolution_status IN ('PENDING', 'IN_PROGRESS', 'RECONCILED', 'EXHAUSTED', 'ESCALATED_TO_HANDOFF', 'CANCELLED')",
            name=op.f("ck_recovery_tasks_resolution_status_valid"),
        ),
        sa.CheckConstraint(
            "retry_count >= 0", name=op.f("ck_recovery_tasks_retry_count_nonnegative")
        ),
        sa.CheckConstraint(
            "workflow_state IN ('STARTED', 'IDENTITY_PENDING', 'IDENTITY_VERIFIED', 'CONSENT_PENDING', 'INTENT_CAPTURED', 'AWAITING_CONFIRMATION', 'COMMIT_PENDING', 'COMMIT_UNKNOWN', 'VERIFIED_BOOKING', 'RESCHEDULED', 'CANCELLED', 'URGENT_ESCALATION', 'HUMAN_HANDOFF', 'COMPLETED', 'FAILED')",
            name=op.f("ck_recovery_tasks_workflow_state_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id", "action_intent_id"],
            ["action_intents.hospital_id", "action_intents.id"],
            name="fk_recovery_tasks_hospital_action_intent",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id", "journey_id"],
            ["patient_journeys.hospital_id", "patient_journeys.id"],
            name="fk_recovery_tasks_hospital_journey",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id"],
            ["hospitals.id"],
            name=op.f("fk_recovery_tasks_hospital_id_hospitals"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_recovery_tasks")),
        sa.UniqueConstraint(
            "hospital_id",
            "idempotency_key",
            name="uq_recovery_tasks_hospital_idempotency_key",
        ),
    )
    op.create_index(
        "ix_recovery_tasks_due",
        "recovery_tasks",
        ["hospital_id", "resolution_status", "next_retry_at"],
        unique=False,
    )

    # 12. handoff_tasks
    op.create_table(
        "handoff_tasks",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("hospital_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("journey_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("patient_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("department_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("escalation_reason", sa.String(length=128), nullable=False),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column(
            "priority",
            sa.String(length=16),
            server_default=sa.text("'MEDIUM'"),
            nullable=False,
        ),
        sa.Column(
            "queue_name",
            sa.String(length=64),
            server_default=sa.text("'RECEPTION_DESK'"),
            nullable=False,
        ),
        sa.Column("assigned_staff_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("acknowledged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "resolution_status",
            sa.String(length=32),
            server_default=sa.text("'OPEN'"),
            nullable=False,
        ),
        sa.Column("escalation_deadline", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolution_notes", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(assigned_staff_id IS NOT NULL) OR (acknowledged_at IS NULL)",
            name=op.f("ck_handoff_tasks_acknowledged_at_requires_staff"),
        ),
        sa.CheckConstraint(
            "(assigned_staff_id IS NOT NULL) OR (assigned_at IS NULL)",
            name=op.f("ck_handoff_tasks_assigned_at_requires_staff"),
        ),
        sa.CheckConstraint(
            "priority IN ('LOW', 'MEDIUM', 'HIGH', 'URGENT')",
            name=op.f("ck_handoff_tasks_priority_valid"),
        ),
        sa.CheckConstraint(
            "resolution_status IN ('OPEN', 'ASSIGNED', 'ACKNOWLEDGED', 'IN_PROGRESS', 'RESOLVED', 'ESCALATED', 'CANCELLED')",
            name=op.f("ck_handoff_tasks_resolution_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id", "assigned_staff_id"],
            ["staff_profiles.hospital_id", "staff_profiles.id"],
            name="fk_handoff_tasks_hospital_staff",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id", "department_id"],
            ["departments.hospital_id", "departments.id"],
            name="fk_handoff_tasks_hospital_department",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id", "journey_id"],
            ["patient_journeys.hospital_id", "patient_journeys.id"],
            name="fk_handoff_tasks_hospital_journey",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id", "patient_id"],
            ["patients.hospital_id", "patients.id"],
            name="fk_handoff_tasks_hospital_patient",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id"],
            ["hospitals.id"],
            name=op.f("fk_handoff_tasks_hospital_id_hospitals"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_handoff_tasks")),
    )
    op.create_index(
        "ix_handoff_tasks_queue_sla",
        "handoff_tasks",
        ["hospital_id", "resolution_status", "priority", "escalation_deadline"],
        unique=False,
    )

    # 13. audit_events
    op.create_table(
        "audit_events",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("hospital_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("journey_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("actor_type", sa.String(length=32), nullable=False),
        sa.Column("actor_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("entity_type", sa.String(length=48), nullable=False),
        sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "actor_type IN ('SYSTEM', 'PATIENT', 'STAFF', 'AI_ORCHESTRATOR', 'RECOVERY_WORKER')",
            name=op.f("ck_audit_events_actor_type_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id", "journey_id"],
            ["patient_journeys.hospital_id", "patient_journeys.id"],
            name="fk_audit_events_hospital_journey",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id"],
            ["hospitals.id"],
            name=op.f("fk_audit_events_hospital_id_hospitals"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_events")),
    )
    op.create_index(
        "ix_audit_events_entity",
        "audit_events",
        ["hospital_id", "entity_type", "entity_id"],
        unique=False,
    )
    op.create_index(
        "ix_audit_events_hospital_occurred",
        "audit_events",
        ["hospital_id", "occurred_at"],
        unique=False,
    )

    # 14. knowledge_documents
    op.create_table(
        "knowledge_documents",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("hospital_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("department_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("doc_code", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("category", sa.String(length=48), nullable=False),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("source_reference", sa.String(length=255), nullable=False),
        sa.Column(
            "approval_status",
            sa.String(length=24),
            server_default=sa.text("'DRAFT'"),
            nullable=False,
        ),
        sa.Column("approved_by_staff_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("checksum_sha256", sa.String(length=64), nullable=False),
        sa.Column(
            "is_active",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "approval_status IN ('DRAFT', 'APPROVED', 'ARCHIVED', 'REJECTED')",
            name=op.f("ck_knowledge_documents_approval_status_valid"),
        ),
        sa.CheckConstraint(
            "(approval_status <> 'APPROVED') OR (approved_at IS NOT NULL)",
            name=op.f("ck_knowledge_documents_approved_at_required_when_approved"),
        ),
        sa.CheckConstraint(
            "category IN ('POLICY', 'FAQ', 'PREPARATION', 'BILLING', 'VISITING_HOURS', 'EMERGENCY_PROTOCOL')",
            name=op.f("ck_knowledge_documents_category_valid"),
        ),
        sa.CheckConstraint(
            "version >= 1", name=op.f("ck_knowledge_documents_version_positive")
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id", "approved_by_staff_id"],
            ["staff_profiles.hospital_id", "staff_profiles.id"],
            name="fk_knowledge_documents_hospital_staff",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id", "department_id"],
            ["departments.hospital_id", "departments.id"],
            name="fk_knowledge_documents_hospital_department",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id"],
            ["hospitals.id"],
            name=op.f("fk_knowledge_documents_hospital_id_hospitals"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_knowledge_documents")),
        sa.UniqueConstraint(
            "hospital_id",
            "doc_code",
            "version",
            name="uq_knowledge_documents_hospital_code_version",
        ),
        sa.UniqueConstraint("hospital_id", "id", name="uq_knowledge_documents_hospital_id_id"),
    )
    op.create_index(
        "ix_knowledge_documents_hospital_approved",
        "knowledge_documents",
        ["hospital_id", "approval_status", "is_active"],
        unique=False,
    )

    # 15. knowledge_chunks
    op.create_table(
        "knowledge_chunks",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("hospital_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("chunk_text", sa.Text(), nullable=False),
        sa.Column("token_count", sa.Integer(), nullable=True),
        sa.Column("embedding", Vector(1536), nullable=True),
        sa.Column("embedding_model", sa.String(length=64), nullable=True),
        sa.Column(
            "metadata_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "chunk_index >= 0", name=op.f("ck_knowledge_chunks_chunk_index_nonnegative")
        ),
        sa.CheckConstraint(
            "(token_count IS NULL) OR (token_count >= 0)",
            name=op.f("ck_knowledge_chunks_token_count_nonnegative"),
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id", "document_id"],
            ["knowledge_documents.hospital_id", "knowledge_documents.id"],
            name="fk_knowledge_chunks_hospital_document",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["hospital_id"],
            ["hospitals.id"],
            name=op.f("fk_knowledge_chunks_hospital_id_hospitals"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_knowledge_chunks")),
        sa.UniqueConstraint(
            "hospital_id",
            "document_id",
            "chunk_index",
            name="uq_knowledge_chunks_hospital_doc_index",
        ),
    )
    op.create_index(
        "ix_knowledge_chunks_embedding_hnsw",
        "knowledge_chunks",
        ["embedding"],
        unique=False,
        postgresql_using="hnsw",
        postgresql_with={"m": 16, "ef_construction": 64},
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )

    # Enable Row Level Security (default-deny for anon/authenticated PostgREST clients)
    # and revoke table privileges from Supabase anon/authenticated roles when present.
    for table_name in ALL_TABLES:
        op.execute(sa.text(f"ALTER TABLE {table_name} ENABLE ROW LEVEL SECURITY"))

    op.execute(
        sa.text(
            """
            DO $$
            DECLARE
                tbl TEXT;
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
                    FOREACH tbl IN ARRAY ARRAY[
                        'hospitals', 'departments', 'doctors', 'staff_profiles',
                        'patients', 'patient_consents', 'appointment_slots',
                        'patient_journeys', 'appointments', 'action_intents',
                        'recovery_tasks', 'handoff_tasks', 'audit_events',
                        'knowledge_documents', 'knowledge_chunks'
                    ]
                    LOOP
                        EXECUTE format('REVOKE ALL ON TABLE %I FROM anon', tbl);
                    END LOOP;
                END IF;
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
                    FOREACH tbl IN ARRAY ARRAY[
                        'hospitals', 'departments', 'doctors', 'staff_profiles',
                        'patients', 'patient_consents', 'appointment_slots',
                        'patient_journeys', 'appointments', 'action_intents',
                        'recovery_tasks', 'handoff_tasks', 'audit_events',
                        'knowledge_documents', 'knowledge_chunks'
                    ]
                    LOOP
                        EXECUTE format('REVOKE ALL ON TABLE %I FROM authenticated', tbl);
                    END LOOP;
                END IF;
            END $$;
            """
        )
    )


def downgrade() -> None:
    """Drop all 15 Phase 2 CareLoop tables in reverse dependency order."""
    for table_name in reversed(ALL_TABLES):
        op.drop_table(table_name)
