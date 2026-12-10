"""Hospital, department, doctor, and staff profile ORM models."""

import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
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
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

STAFF_ROLES = (
    "RECEPTIONIST",
    "COORDINATOR",
    "NURSE_TRIAGE",
    "SUPERVISOR",
    "BILLING_DESK",
)


class Hospital(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Top-level hospital tenant entity."""

    __tablename__ = "hospitals"
    __table_args__ = (
        UniqueConstraint("code", name="uq_hospitals_code"),
        CheckConstraint("char_length(trim(code)) > 0", name="code_nonempty"),
        CheckConstraint("char_length(trim(name)) > 0", name="name_nonempty"),
        CheckConstraint("char_length(trim(timezone)) > 0", name="timezone_nonempty"),
    )

    code: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    timezone: Mapped[str] = mapped_column(
        String(64), nullable=False, default="Asia/Kolkata", server_default=text("'Asia/Kolkata'")
    )
    phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    address: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_synthetic: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    settings_json: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )

    departments: Mapped[list["Department"]] = relationship(back_populates="hospital")
    doctors: Mapped[list["Doctor"]] = relationship(back_populates="hospital")
    staff_profiles: Mapped[list["StaffProfile"]] = relationship(back_populates="hospital")


class Department(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Clinical department scoped to a single hospital."""

    __tablename__ = "departments"
    __table_args__ = (
        UniqueConstraint("hospital_id", "code", name="uq_departments_hospital_code"),
        UniqueConstraint("hospital_id", "id", name="uq_departments_hospital_id_id"),
        CheckConstraint("char_length(trim(code)) > 0", name="code_nonempty"),
        CheckConstraint("char_length(trim(name)) > 0", name="name_nonempty"),
        Index("ix_departments_hospital_active", "hospital_id", "is_active"),
    )

    hospital_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("hospitals.id", ondelete="RESTRICT"),
        nullable=False,
    )
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    floor_location: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )

    hospital: Mapped["Hospital"] = relationship(back_populates="departments")
    doctors: Mapped[list["Doctor"]] = relationship(
        back_populates="department",
        overlaps="hospital,doctors",
    )


class Doctor(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Doctor profile scoped to a hospital and clinical department."""

    __tablename__ = "doctors"
    __table_args__ = (
        ForeignKeyConstraint(
            ["hospital_id", "department_id"],
            ["departments.hospital_id", "departments.id"],
            name="fk_doctors_hospital_department",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("hospital_id", "employee_code", name="uq_doctors_hospital_emp_code"),
        UniqueConstraint("hospital_id", "id", name="uq_doctors_hospital_id_id"),
        CheckConstraint(
            "consultation_duration_minutes BETWEEN 5 AND 180",
            name="consultation_duration_range",
        ),
        Index("ix_doctors_hospital_dept_active", "hospital_id", "department_id", "is_active"),
    )

    hospital_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("hospitals.id", ondelete="RESTRICT"),
        nullable=False,
    )
    department_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    employee_code: Mapped[str] = mapped_column(String(64), nullable=False)
    full_name: Mapped[str] = mapped_column(String(160), nullable=False)
    specialization: Mapped[str] = mapped_column(String(160), nullable=False)
    qualification: Mapped[str | None] = mapped_column(String(160), nullable=True)
    consultation_duration_minutes: Mapped[int] = mapped_column(
        Integer, nullable=False, default=20, server_default=text("20")
    )
    languages_spoken: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=lambda: ["en"], server_default=text("'[\"en\"]'::jsonb")
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )

    hospital: Mapped["Hospital"] = relationship(
        back_populates="doctors",
        overlaps="department,doctors",
    )
    department: Mapped["Department"] = relationship(
        back_populates="doctors",
        overlaps="hospital,doctors",
    )


class StaffProfile(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Hospital staff member eligible to own and resolve handoff tasks."""

    __tablename__ = "staff_profiles"
    __table_args__ = (
        ForeignKeyConstraint(
            ["hospital_id", "department_id"],
            ["departments.hospital_id", "departments.id"],
            name="fk_staff_profiles_hospital_department",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("hospital_id", "staff_code", name="uq_staff_profiles_hospital_code"),
        UniqueConstraint("hospital_id", "id", name="uq_staff_profiles_hospital_id_id"),
        CheckConstraint(
            f"role IN {STAFF_ROLES}",
            name="role_valid",
        ),
        Index("ix_staff_profiles_hospital_duty", "hospital_id", "on_duty", "is_active"),
    )

    hospital_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("hospitals.id", ondelete="RESTRICT"),
        nullable=False,
    )
    department_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True
    )
    staff_code: Mapped[str] = mapped_column(String(64), nullable=False)
    full_name: Mapped[str] = mapped_column(String(160), nullable=False)
    role: Mapped[str] = mapped_column(String(48), nullable=False)
    email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    on_duty: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )

    hospital: Mapped["Hospital"] = relationship(back_populates="staff_profiles")
