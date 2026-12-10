"""Schemas for the development/test-only synthetic demo authentication token endpoint."""

from __future__ import annotations

from typing import Literal
import uuid

from pydantic import BaseModel, Field, model_validator


class DemoTokenRequest(BaseModel):
    """Request to mint a synthetic demo bearer token in development/test."""

    hospital_code: str = Field(min_length=2, max_length=64)
    actor_type: Literal["STAFF", "PATIENT"]
    staff_code: str | None = Field(default=None, max_length=64)
    mrn: str | None = Field(default=None, max_length=64)
    phone: str | None = Field(default=None, max_length=32)

    @model_validator(mode="after")
    def _validate_actor_fields(self) -> "DemoTokenRequest":
        if self.actor_type == "STAFF" and not (self.staff_code and self.staff_code.strip()):
            raise ValueError("staff_code is required when actor_type is STAFF.")
        if self.actor_type == "PATIENT" and not (
            self.mrn and self.mrn.strip() and self.phone and self.phone.strip()
        ):
            raise ValueError("Both mrn and phone are required when actor_type is PATIENT.")
        return self


class DemoTokenResponse(BaseModel):
    """Issued synthetic demo bearer token response."""

    access_token: str
    token_type: Literal["bearer"] = "bearer"
    auth_mode: Literal["synthetic_demo"] = "synthetic_demo"
    expires_in_seconds: int
    hospital_id: uuid.UUID
    actor_type: Literal["STAFF", "PATIENT"]
    actor_id: uuid.UUID
    role: str
    notice: str


class AuthMeResponse(BaseModel):
    """Server-verified identity summary for the current authenticated bearer token."""

    hospital_id: uuid.UUID
    actor_type: Literal["STAFF", "PATIENT"]
    actor_id: uuid.UUID
    role: str
    auth_mode: Literal["synthetic_demo", "supabase_jwt"]
