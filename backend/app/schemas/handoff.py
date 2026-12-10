"""Pydantic schemas for accountable human handoff queue, assignment, acknowledgement, and escalation."""

from __future__ import annotations

from datetime import datetime
from typing import Any
import uuid

from pydantic import BaseModel, Field


class HandoffAuditEntry(BaseModel):
    """Audit event attached to a handoff task lifecycle."""

    id: uuid.UUID
    event_type: str
    actor_type: str
    actor_id: uuid.UUID | None = None
    details: dict[str, Any] = Field(default_factory=dict)
    occurred_at: datetime


class HandoffTaskDetail(BaseModel):
    """Accountable human handoff record with ownership, SLA status, and optional audit history."""

    id: uuid.UUID
    hospital_id: uuid.UUID
    journey_id: uuid.UUID
    patient_id: uuid.UUID | None = None
    department_id: uuid.UUID | None = None
    escalation_reason: str
    summary: str | None = None
    priority: str
    queue_name: str
    assigned_staff_id: uuid.UUID | None = None
    assigned_staff_name: str | None = None
    assigned_staff_role: str | None = None
    assigned_at: datetime | None = None
    acknowledged_at: datetime | None = None
    resolution_status: str
    escalation_deadline: datetime
    is_overdue: bool = False
    resolved_at: datetime | None = None
    resolution_notes: str | None = None
    created_at: datetime
    updated_at: datetime
    audit_history: list[HandoffAuditEntry] = Field(default_factory=list)


class HandoffTaskListResponse(BaseModel):
    items: list[HandoffTaskDetail]
    total: int
    overdue_count: int = 0


class HandoffAssignRequest(BaseModel):
    staff_id: uuid.UUID
    queue_name: str | None = Field(default=None, max_length=64)
    note: str | None = Field(default=None, max_length=300)


class HandoffAcknowledgeRequest(BaseModel):
    note: str | None = Field(default=None, max_length=300)


class HandoffResolveRequest(BaseModel):
    resolution_notes: str = Field(min_length=2, max_length=1000)


class HandoffOverdueEscalationResponse(BaseModel):
    escalated_count: int
    escalated_tasks: list[HandoffTaskDetail] = Field(default_factory=list)


class HandoffStaffOption(BaseModel):
    """Eligible hospital staff member available for handoff assignment."""

    id: uuid.UUID
    staff_code: str
    full_name: str
    role: str
    on_duty: bool


class HandoffStaffListResponse(BaseModel):
    items: list[HandoffStaffOption]
    total: int
