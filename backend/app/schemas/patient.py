"""Pydantic schemas for synthetic patient registration, identification, and consents."""

from __future__ import annotations

from datetime import date, datetime
import re
from typing import Literal
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.patient import CONSENT_CHANNELS, CONSENT_STATUSES, CONSENT_TYPES

_PHONE_CANONICAL_RE = re.compile(r"[^0-9+]")


def normalize_phone(raw_phone: str) -> str:
    """Normalize phone spacing/formatting while enforcing digit presence."""
    cleaned = _PHONE_CANONICAL_RE.sub("", raw_phone.strip())
    digits = cleaned.lstrip("+")
    if len(digits) < 7 or len(digits) > 15 or not digits.isdigit():
        raise ValueError("Phone number must contain between 7 and 15 digits.")
    return cleaned


class PatientConsentInput(BaseModel):
    """Consent record captured during patient registration or intake."""

    consent_type: Literal[
        "VOICE_RECORDING",
        "APPOINTMENT_ORCHESTRATION",
        "DATA_PROCESSING",
        "SMS_REMINDER",
    ]
    status: Literal["GRANTED", "REVOKED", "EXPIRED", "PENDING"] = "GRANTED"
    policy_version: str = Field(default="v1", min_length=1, max_length=32)
    channel: Literal["VOICE", "WEB", "DESK"] = "DESK"
    evidence_ref: str | None = Field(default=None, max_length=128)


class PatientConsentSummary(BaseModel):
    """Persisted patient consent summary."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    consent_type: str
    status: str
    policy_version: str
    channel: str
    granted_at: datetime | None = None
    revoked_at: datetime | None = None
    expires_at: datetime | None = None


class PatientRegisterRequest(BaseModel):
    """Synthetic patient registration request."""

    hospital_id: uuid.UUID
    full_name: str = Field(min_length=2, max_length=160)
    phone: str = Field(min_length=7, max_length=32)
    date_of_birth: date | None = None
    gender: str | None = Field(default=None, max_length=32)
    preferred_language: str = Field(default="en", min_length=2, max_length=16)
    mrn: str | None = Field(default=None, min_length=3, max_length=64)
    is_synthetic: bool = True
    consents: list[PatientConsentInput] = Field(default_factory=list)

    @field_validator("full_name")
    @classmethod
    def _clean_name(cls, value: str) -> str:
        cleaned = " ".join(value.strip().split())
        if len(cleaned) < 2:
            raise ValueError("full_name must contain at least 2 non-space characters.")
        return cleaned

    @field_validator("phone")
    @classmethod
    def _validate_phone(cls, value: str) -> str:
        return normalize_phone(value)

    @field_validator("date_of_birth")
    @classmethod
    def _validate_dob(cls, value: date | None) -> date | None:
        if value is not None and value > date.today():
            raise ValueError("date_of_birth cannot be in the future.")
        return value

    @field_validator("preferred_language")
    @classmethod
    def _normalize_lang(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if not cleaned.isalpha():
            raise ValueError("preferred_language must be an alphabetic language code.")
        return cleaned

    @field_validator("mrn")
    @classmethod
    def _clean_mrn(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if len(cleaned) < 3:
            raise ValueError("mrn must be at least 3 characters.")
        return cleaned

    @field_validator("is_synthetic")
    @classmethod
    def _require_synthetic(cls, value: bool) -> bool:
        if value is not True:
            raise ValueError("Only synthetic patient data (is_synthetic=true) is permitted.")
        return value


class PatientSummary(BaseModel):
    """Patient profile returned only to authorized callers."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    hospital_id: uuid.UUID
    mrn: str
    full_name: str
    phone: str
    date_of_birth: date | None = None
    gender: str | None = None
    preferred_language: str
    is_synthetic: bool
    is_active: bool


class PatientResponse(BaseModel):
    """Response for patient registration."""

    patient: PatientSummary
    consents: list[PatientConsentSummary] = Field(default_factory=list)


class PatientIdentifyRequest(BaseModel):
    """Multi-factor synthetic patient identification request.

    Name-only identification is strictly rejected.
    """

    hospital_id: uuid.UUID
    phone: str | None = Field(default=None, max_length=32)
    mrn: str | None = Field(default=None, max_length=64)
    date_of_birth: date | None = None
    full_name: str | None = Field(default=None, max_length=160)

    @field_validator("phone")
    @classmethod
    def _validate_optional_phone(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return normalize_phone(value)

    @field_validator("mrn")
    @classmethod
    def _clean_optional_mrn(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return value.strip()

    @model_validator(mode="after")
    def _enforce_identity_boundary(self) -> "PatientIdentifyRequest":
        has_phone = self.phone is not None
        has_mrn = self.mrn is not None
        has_dob = self.date_of_birth is not None

        valid_combo = (has_phone and has_dob) or (has_mrn and has_dob) or (has_mrn and has_phone)
        if not valid_combo:
            raise ValueError(
                "Patient identification cannot rely solely on name or a single field. "
                "Provide (phone + date_of_birth), (mrn + date_of_birth), or (mrn + phone)."
            )
        return self


class PatientIdentifyResponse(BaseModel):
    """Authenticated patient identification result with explicit verification boundary."""

    verified: bool
    verification_level: Literal["SYNTHETIC_DEMO_MULTI_FACTOR"]
    verification_notice: str
    patient: PatientSummary
    consents: list[PatientConsentSummary] = Field(default_factory=list)
