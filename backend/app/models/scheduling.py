"""Appointment slot and appointment ORM models with verified-commit constraints."""

from datetime import datetime
import uuid

from sqlalchemy import (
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
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin, utc_now

SLOT_STATUSES = ("AVAILABLE", "HELD", "BOOKED", "BLOCKED", "CANCELLED")
APPOINTMENT_STATUSES = ("CONFIRMED", "RESCHEDULED", "CANCELLED", "COMPLETED", "NO_SHOW")
CANCELLATION_ACTORS = ("PATIENT", "STAFF", "SYSTEM")


class AppointmentSlot(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Doctor schedule slot supporting unique slot allocation and locking."""

    __tablename__ = "appointment_slots"
    __table_args__ = (
        ForeignKeyConstraint(
            ["hospital_id", "department_id"],
            ["departments.hospital_id", "departments.id"],
            name="fk_appointment_slots_hospital_department",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["hospital_id", "doctor_id"],
            ["doctors.hospital_id", "doctors.id"],
            name="fk_appointment_slots_hospital_doctor",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "hospital_id",
            "doctor_id",
            "slot_start",
            name="uq_appointment_slots_hospital_doctor_start",
        ),
        UniqueConstraint("hospital_id", "id", name="uq_appointment_slots_hospital_id_id"),
        CheckConstraint("slot_end > slot_start", name="slot_end_after_start"),
        CheckConstraint(f"status IN {SLOT_STATUSES}", name="status_valid"),
        CheckConstraint("version >= 1", name="version_positive"),
        Index(
            "ix_appointment_slots_availability",
            "hospital_id",
            "department_id",
            "doctor_id",
            "status",
            "slot_start",
        ),
    )

    hospital_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("hospitals.id", ondelete="RESTRICT"),
        nullable=False,
    )
    department_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    doctor_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    slot_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    slot_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="AVAILABLE", server_default=text("'AVAILABLE'")
    )
    hold_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )


class Appointment(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Verified patient appointment with concurrency and duplicate-booking protections."""

    __tablename__ = "appointments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["hospital_id", "patient_id"],
            ["patients.hospital_id", "patients.id"],
            name="fk_appointments_hospital_patient",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["hospital_id", "department_id"],
            ["departments.hospital_id", "departments.id"],
            name="fk_appointments_hospital_department",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["hospital_id", "doctor_id"],
            ["doctors.hospital_id", "doctors.id"],
            name="fk_appointments_hospital_doctor",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["hospital_id", "slot_id"],
            ["appointment_slots.hospital_id", "appointment_slots.id"],
            name="fk_appointments_hospital_slot",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["hospital_id", "journey_id"],
            ["patient_journeys.hospital_id", "patient_journeys.id"],
            name="fk_appointments_hospital_journey",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["hospital_id", "rescheduled_from_appointment_id"],
            ["appointments.hospital_id", "appointments.id"],
            name="fk_appointments_rescheduled_from",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "hospital_id", "booking_reference", name="uq_appointments_hospital_booking_ref"
        ),
        UniqueConstraint("hospital_id", "id", name="uq_appointments_hospital_id_id"),
        CheckConstraint(f"status IN {APPOINTMENT_STATUSES}", name="status_valid"),
        CheckConstraint(
            f"(cancelled_by_type IS NULL) OR (cancelled_by_type IN {CANCELLATION_ACTORS})",
            name="cancelled_by_type_valid",
        ),
        CheckConstraint(
            "(status <> 'CANCELLED') OR (cancelled_at IS NOT NULL)",
            name="cancelled_at_required_when_cancelled",
        ),
        # Concurrent booking protection: at most one CONFIRMED appointment per slot
        Index(
            "uq_appointments_active_slot",
            "hospital_id",
            "slot_id",
            unique=True,
            postgresql_where=text("status = 'CONFIRMED'"),
        ),
        # Duplicate active appointment prevention: at most one active CONFIRMED appointment
        # per patient and doctor while active; cancelled/completed/rescheduled rows remain
        # in history and allow future bookings.
        Index(
            "uq_appointments_active_patient_doctor",
            "hospital_id",
            "patient_id",
            "doctor_id",
            unique=True,
            postgresql_where=text("status = 'CONFIRMED'"),
        ),
        Index(
            "ix_appointments_hospital_patient_status",
            "hospital_id",
            "patient_id",
            "status",
        ),
    )

    hospital_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("hospitals.id", ondelete="RESTRICT"),
        nullable=False,
    )
    patient_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    department_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    doctor_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    slot_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    journey_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    rescheduled_from_appointment_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True
    )
    booking_reference: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="CONFIRMED", server_default=text("'CONFIRMED'")
    )
    reason_for_visit: Mapped[str | None] = mapped_column(Text, nullable=True)
    booked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, server_default=text("now()")
    )
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancellation_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    cancelled_by_type: Mapped[str | None] = mapped_column(String(24), nullable=True)
    cancelled_by_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True
    )
