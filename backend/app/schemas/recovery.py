"""Pydantic schemas for durable action intents, journeys, recovery ledger, and handoffs."""

from __future__ import annotations

from datetime import datetime
from typing import Any
import uuid

from pydantic import BaseModel, Field


class RecoveryAttemptEntry(BaseModel):
    """Single recorded recovery attempt entry."""

    attempt: int
    worker_id: str
    outcome: str
    failure_category: str | None = None
    detail: str | None = None
    attempted_at: str


class HandoffTaskSummary(BaseModel):
    """Accountable human handoff record summary."""

    id: uuid.UUID
    hospital_id: uuid.UUID
    journey_id: uuid.UUID
    patient_id: uuid.UUID | None = None
    escalation_reason: str
    summary: str | None = None
    priority: str
    queue_name: str
    assigned_staff_id: uuid.UUID | None = None
    assigned_at: datetime | None = None
    acknowledged_at: datetime | None = None
    resolution_status: str
    escalation_deadline: datetime
    resolved_at: datetime | None = None


class RecoveryTaskSummary(BaseModel):
    """Persistent recovery ledger entry with worker lease and attempt history."""

    id: uuid.UUID
    hospital_id: uuid.UUID
    journey_id: uuid.UUID
    action_intent_id: uuid.UUID | None = None
    workflow_state: str
    action_execution_status: str
    idempotency_key: str
    retry_count: int
    max_retries: int
    failure_category: str
    next_retry_at: datetime | None = None
    lease_expires_at: datetime | None = None
    worker_id: str | None = None
    resolution_status: str
    last_error: str | None = None
    last_attempted_at: datetime | None = None
    resolved_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    attempt_history: list[dict[str, Any]] = Field(default_factory=list)


class RecoveryTaskListResponse(BaseModel):
    items: list[RecoveryTaskSummary]
    total: int


class RecoveryRetryResponse(BaseModel):
    """Outcome of a staff-triggered or worker recovery attempt."""

    task: RecoveryTaskSummary
    action_execution_status: str
    logical_state: str
    reconciliation_outcome: str
    verified_entity_id: uuid.UUID | None = None
    handoff_task: HandoffTaskSummary | None = None


class ActionIntentResponse(BaseModel):
    """Durable verified action intent status and linked recovery/handoff metadata."""

    id: uuid.UUID
    hospital_id: uuid.UUID
    journey_id: uuid.UUID
    patient_id: uuid.UUID | None = None
    action_type: str
    idempotency_key: str
    request_fingerprint: str
    execution_status: str
    logical_state: str
    attempt_count: int
    result_entity_type: str | None = None
    result_entity_id: uuid.UUID | None = None
    verified_at: datetime | None = None
    error_code: str | None = None
    error_detail: str | None = None
    created_at: datetime
    updated_at: datetime
    recovery_task: RecoveryTaskSummary | None = None
    handoff_task: HandoffTaskSummary | None = None


class PatientJourneyResponse(BaseModel):
    """Patient journey state with durable actions, recovery tasks, and handoffs."""

    id: uuid.UUID
    hospital_id: uuid.UUID
    patient_id: uuid.UUID | None = None
    channel: str
    current_state: str
    previous_state: str | None = None
    intent_type: str | None = None
    language: str
    urgency_level: str
    requires_human_handoff: bool
    started_at: datetime
    last_activity_at: datetime
    ended_at: datetime | None = None
    actions: list[ActionIntentResponse] = Field(default_factory=list)
    recovery_tasks: list[RecoveryTaskSummary] = Field(default_factory=list)
    handoff_tasks: list[HandoffTaskSummary] = Field(default_factory=list)
