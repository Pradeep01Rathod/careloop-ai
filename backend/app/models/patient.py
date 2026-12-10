"""Patient and patient consent ORM models."""

from datetime import date, datetime
import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

CONSENT_TYPES = (
    "VOICE_RECORDING",
    "APPOINTMENT_ORCHESTRATION",
    "DATA_PROCESSING",
    "SMS_REMINDER",
)
CONSENT_STATUSES = ("GRANTED", "REVOKED", "EXPIRED", "PENDING")
CONSENT_CHANNELS = ("VOICE", "WEB", "DESK")


class Patient(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Patient record strictly scoped to a hospital tenant."""

    __tablename__ = "patients"
    __table_args__ = (
        UniqueConstraint("hospital_id", "mrn", name="uq_patients_hospital_mrn"),
        UniqueConstraint("hospital_id", "phone", name="uq_patients_hospital_phone"),
        UniqueConstraint("hospital_id", "id", name="uq_patients_hospital_id_id"),
        CheckConstraint("char_length(trim(mrn)) > 0", name="mrn_nonempty"),
        CheckConstraint("char_length(trim(full_name)) > 0", name="full_name_nonempty"),
        CheckConstraint("char_length(trim(phone)) > 0", name="phone_nonempty"),
        Index("ix_patients_hospital_name", "hospital_id", "full_name"),
    )

    hospital_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("hospitals.id", ondelete="RESTRICT"),
        nullable=False,
    )
    mrn: Mapped[str] = mapped_column(String(64), nullable=False)
    full_name: Mapped[str] = mapped_column(String(160), nullable=False)
    phone: Mapped[str] = mapped_column(String(32), nullable=False)
    date_of_birth: Mapped[date | None] = mapped_column(Date, nullable=True)
    gender: Mapped[str | None] = mapped_column(String(32), nullable=True)
    preferred_language: Mapped[str] = mapped_column(
        String(16), nullable=False, default="en", server_default=text("'en'")
    )
    is_synthetic: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )

    consents: Mapped[list["PatientConsent"]] = relationship(back_populates="patient")


class PatientConsent(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Auditable patient consent state for voice, orchestration, and reminders."""

    __tablename__ = "patient_consents"
    __table_args__ = (
        ForeignKeyConstraint(
            ["hospital_id", "patient_id"],
            ["patients.hospital_id", "patients.id"],
            name="fk_patient_consents_hospital_patient",
            ondelete="RESTRICT",
        ),
        CheckConstraint(f"consent_type IN {CONSENT_TYPES}", name="consent_type_valid"),
        CheckConstraint(f"status IN {CONSENT_STATUSES}", name="status_valid"),
        CheckConstraint(f"channel IN {CONSENT_CHANNELS}", name="channel_valid"),
        CheckConstraint(
            "(status <> 'GRANTED') OR (granted_at IS NOT NULL)",
            name="granted_at_required_when_granted",
        ),
        CheckConstraint(
            "(status <> 'REVOKED') OR (revoked_at IS NOT NULL)",
            name="revoked_at_required_when_revoked",
        ),
        Index(
            "ix_patient_consents_lookup",
            "hospital_id",
            "patient_id",
            "consent_type",
            "status",
        ),
    )

    hospital_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("hospitals.id", ondelete="RESTRICT"),
        nullable=False,
    )
    patient_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    consent_type: Mapped[str] = mapped_column(String(48), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    policy_version: Mapped[str] = mapped_column(String(32), nullable=False)
    channel: Mapped[str] = mapped_column(
        String(24), nullable=False, default="VOICE", server_default=text("'VOICE'")
    )
    granted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    evidence_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)

    patient: Mapped["Patient"] = relationship(back_populates="consents")
