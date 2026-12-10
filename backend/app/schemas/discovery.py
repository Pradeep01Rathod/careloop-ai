"""Pydantic schemas for hospital, department, doctor, and slot discovery APIs."""

from __future__ import annotations

from datetime import datetime
import uuid

from pydantic import BaseModel, ConfigDict, Field


class HospitalSummary(BaseModel):
    """Public directory summary of an active hospital tenant."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    code: str
    name: str
    timezone: str
    phone: str | None = None
    address: str | None = None
    is_synthetic: bool
    is_active: bool


class HospitalListResponse(BaseModel):
    items: list[HospitalSummary]
    total: int


class DepartmentSummary(BaseModel):
    """Public summary of an active clinical department."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    hospital_id: uuid.UUID
    code: str
    name: str
    description: str | None = None
    floor_location: str | None = None
    is_active: bool


class DepartmentListResponse(BaseModel):
    items: list[DepartmentSummary]
    total: int


class DoctorSummary(BaseModel):
    """Public summary of an active doctor."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    hospital_id: uuid.UUID
    department_id: uuid.UUID
    employee_code: str
    full_name: str
    specialization: str
    qualification: str | None = None
    consultation_duration_minutes: int
    languages_spoken: list[str] = Field(default_factory=list)
    is_active: bool


class DoctorListResponse(BaseModel):
    items: list[DoctorSummary]
    total: int


class SlotSummary(BaseModel):
    """Public summary of an available future appointment slot in Asia/Kolkata time."""

    id: uuid.UUID
    hospital_id: uuid.UUID
    department_id: uuid.UUID
    doctor_id: uuid.UUID
    slot_start: datetime
    slot_end: datetime
    timezone: str = "Asia/Kolkata"
    status: str


class SlotListResponse(BaseModel):
    items: list[SlotSummary]
    total: int
    timezone: str = "Asia/Kolkata"
