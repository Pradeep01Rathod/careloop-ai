"""Pydantic schemas for persistent AI conversation state and turn responses."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
import uuid

from pydantic import BaseModel, Field, field_validator

from app.schemas.knowledge import KnowledgeSourceRef


class ConversationStartRequest(BaseModel):
    """Start a persistent conversation journey."""

    hospital_id: uuid.UUID | None = None
    patient_id: uuid.UUID | None = None
    channel: Literal["VOICE", "CHAT", "WEB", "DESK"] = "CHAT"
    language: str = Field(default="en", min_length=2, max_length=16)
    initial_message: str | None = Field(default=None, min_length=1, max_length=1200)
    message_id: str | None = Field(default=None, min_length=1, max_length=128)

    @field_validator("initial_message")
    @classmethod
    def _clean_initial(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class ConversationMessageRequest(BaseModel):
    """Submit a patient message turn with an optional stable message_id for safe retries."""

    message: str = Field(min_length=1, max_length=1200)
    message_id: str | None = Field(default=None, min_length=1, max_length=128)

    @field_validator("message")
    @classmethod
    def _clean_message(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("message cannot be empty.")
        return cleaned


class PendingConfirmationView(BaseModel):
    """Explicit confirmation summary shown before executing any mutation."""

    action_type: str
    summary: str
    idempotency_key: str
    details: dict[str, Any] = Field(default_factory=dict)


class ConversationTelemetry(BaseModel):
    """Measured AI and tool execution telemetry without secrets."""

    model_used: str | None = None
    ai_provider_status: str = "not_called"
    ai_latency_ms: float = 0.0
    tool_latency_ms: float = 0.0
    end_to_end_latency_ms: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class ConversationResponse(BaseModel):
    """Structured response for conversation start and message turns."""

    conversation_id: uuid.UUID
    journey_id: uuid.UUID
    hospital_id: uuid.UUID
    patient_id: uuid.UUID | None = None
    language: str = "en"
    current_state: str
    previous_state: str | None = None
    db_journey_state: str
    active_intent: str | None = None
    assistant_response: str
    next_required_information: str | None = None
    pending_confirmation: PendingConfirmationView | None = None
    verified_action_result: dict[str, Any] | None = None
    recovery_status: dict[str, Any] | None = None
    handoff_status: dict[str, Any] | None = None
    knowledge_sources: list[KnowledgeSourceRef] = Field(default_factory=list)
    duplicate_replay: bool = False
    message_id: str | None = None
    telemetry: ConversationTelemetry = Field(default_factory=ConversationTelemetry)


class ConversationStatusResponse(BaseModel):
    """Read-only status snapshot of a persistent conversation journey."""

    conversation_id: uuid.UUID
    journey_id: uuid.UUID
    hospital_id: uuid.UUID
    patient_id: uuid.UUID | None = None
    language: str = "en"
    current_state: str
    db_journey_state: str
    active_intent: str | None = None
    urgency_level: str
    requires_human_handoff: bool
    next_required_information: str | None = None
    pending_confirmation: PendingConfirmationView | None = None
    verified_action_result: dict[str, Any] | None = None
    recovery_status: dict[str, Any] | None = None
    handoff_status: dict[str, Any] | None = None
    last_activity_at: datetime
