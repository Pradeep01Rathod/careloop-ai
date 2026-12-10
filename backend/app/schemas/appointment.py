"""Pydantic schemas for atomic appointment booking, retrieval, rescheduling, and cancellation."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
import uuid

from pydantic import BaseModel, Field, field_validator


class AppointmentHospitalInfo(BaseModel):
    id: uuid.UUID
    code: str
    name: str
    timezone: str


class AppointmentDepartmentInfo(BaseModel):
    id: uuid.UUID
    code: str
    name: str
    floor_location: str | None = None


class AppointmentDoctorInfo(BaseModel):
    id: uuid.UUID
    employee_code: str
    full_name: str
    specialization: str
    consultation_duration_minutes: int


class AppointmentSlotInfo(BaseModel):
    id: uuid.UUID
    slot_start: datetime
    slot_end: datetime
    timezone: str = "Asia/Kolkata"
    status: str


class AppointmentReadResponse(BaseModel):
    """Full appointment view returned after verified read-back or authorized retrieval."""

    id: uuid.UUID
    booking_reference: str
    status: str
    hospital_id: uuid.UUID
    patient_id: uuid.UUID
    journey_id: uuid.UUID | None = None
    rescheduled_from_appointment_id: uuid.UUID | None = None
    reason_for_visit: str | None = None
    booked_at: datetime
    cancelled_at: datetime | None = None
    cancellation_reason: str | None = None
    hospital: AppointmentHospitalInfo
    department: AppointmentDepartmentInfo
    doctor: AppointmentDoctorInfo
    slot: AppointmentSlotInfo


class AppointmentBookRequest(BaseModel):
    """Request payload for atomic appointment booking."""

    hospital_id: uuid.UUID
    patient_id: uuid.UUID
    department_id: uuid.UUID
    doctor_id: uuid.UUID
    slot_id: uuid.UUID
    journey_id: uuid.UUID | None = None
    reason_for_visit: str | None = Field(default=None, max_length=500)
    channel: Literal["VOICE", "CHAT", "WEB", "DESK"] = "WEB"
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)

    @field_validator("reason_for_visit")
    @classmethod
    def _clean_reason(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = " ".join(value.strip().split())
        return cleaned or None


class AppointmentBookingResponse(BaseModel):
    """Booking outcome returned only after fresh-transaction DB read-back verification."""

    verified: bool
    verification_status: Literal["VERIFIED_COMMITTED"]
    idempotent_replay: bool
    action_intent_id: uuid.UUID
    idempotency_key: str
    appointment: AppointmentReadResponse


class AppointmentRescheduleRequest(BaseModel):
    """Request payload for atomic appointment rescheduling."""

    new_slot_id: uuid.UUID
    reason: str | None = Field(default=None, max_length=500)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)

    @field_validator("reason")
    @classmethod
    def _clean_reason(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = " ".join(value.strip().split())
        return cleaned or None


class AppointmentRescheduleResponse(BaseModel):
    """Reschedule outcome returned after atomic swap and fresh-transaction read-back."""

    verified: bool
    verification_status: Literal["VERIFIED_COMMITTED"]
    idempotent_replay: bool
    action_intent_id: uuid.UUID
    idempotency_key: str
    previous_appointment_id: uuid.UUID
    previous_status: str
    released_slot_id: uuid.UUID
    appointment: AppointmentReadResponse


class AppointmentCancelRequest(BaseModel):
    """Request payload for atomic appointment cancellation."""

    cancellation_reason: str | None = Field(default=None, max_length=500)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)

    @field_validator("cancellation_reason")
    @classmethod
    def _clean_reason(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = " ".join(value.strip().split())
        return cleaned or None


class AppointmentCancelResponse(BaseModel):
    """Cancellation outcome returned after slot release and fresh-transaction read-back."""

    verified: bool
    verification_status: Literal["VERIFIED_COMMITTED"]
    idempotent_replay: bool
    action_intent_id: uuid.UUID
    idempotency_key: str
    released_slot_id: uuid.UUID
    appointment: AppointmentReadResponse
