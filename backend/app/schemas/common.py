"""Shared Pydantic schemas and Asia/Kolkata timezone formatting helpers."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field

IST = ZoneInfo("Asia/Kolkata")


def to_ist(dt: datetime) -> datetime:
    """Convert a datetime (aware or naive-UTC) into timezone-aware Asia/Kolkata time."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(IST)


class ErrorDetail(BaseModel):
    """Consistent structured error detail without internal leakage."""

    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class ErrorResponse(BaseModel):
    """Standard envelope returned by all API error handlers."""

    error: ErrorDetail
