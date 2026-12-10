"""Pydantic schemas for CareLoop AI Phase 6 voice APIs."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
import uuid

from pydantic import BaseModel, Field

from app.schemas.conversation import ConversationResponse, ConversationStatusResponse
from app.schemas.knowledge import KnowledgeSourceRef


class VoiceTranscribeResponse(BaseModel):
    """Response from Smallest.ai Pulse STT endpoint."""

    provider_status: str
    model_used: str
    language: str
    transcript: str
    stt_latency_ms: float
    audio_format: str
    audio_bytes: int
    audio_duration_seconds: float | None = None
    error_code: str | None = None


class VoiceSynthesizeRequest(BaseModel):
    """Request payload for Smallest.ai Lightning v3.1 Pro TTS."""

    text: str = Field(min_length=1, max_length=1500)
    language: str = Field(default="en", min_length=2, max_length=16)
    voice_id: str | None = Field(default=None, max_length=64)
    sample_rate: int = Field(default=24000, ge=8000, le=48000)
    output_format: Literal["wav"] = "wav"


class VoiceSynthesizeMetadata(BaseModel):
    """Metadata returned in headers or JSON for TTS generation."""

    provider_status: str
    model_used: str
    voice_id: str
    language: str
    sample_rate: int
    output_format: str
    tts_latency_ms: float
    audio_bytes: int
    audio_base64: str | None = None
    error_code: str | None = None


class VoiceConversationStartRequest(BaseModel):
    """Start a persistent VOICE conversation with optional spoken greeting synthesis."""

    hospital_id: uuid.UUID | None = None
    patient_id: uuid.UUID | None = None
    language: str = Field(default="en", min_length=2, max_length=16)
    initial_message: str | None = Field(default=None, min_length=1, max_length=1200)
    message_id: str | None = Field(default=None, min_length=1, max_length=128)
    synthesize_greeting: bool = True


class VoiceLatencyTelemetry(BaseModel):
    """Separately measured STT, GPT-5 Nano, DB tool, and TTS latencies."""

    stt_latency_ms: float = 0.0
    ai_latency_ms: float = 0.0
    tool_latency_ms: float = 0.0
    tts_latency_ms: float = 0.0
    end_to_end_latency_ms: float = 0.0
    stt_provider_status: str = "not_called"
    ai_provider_status: str = "not_called"
    tts_provider_status: str = "not_called"
    model_used: str | None = None
    stt_model: str = "pulse"
    tts_model: str = "lightning_v3.1_pro"
    voice_id: str = "meher"
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class VoiceTurnResponse(BaseModel):
    """Complete audio-to-audio (or text-fallback) voice conversation turn response."""

    conversation_id: uuid.UUID
    journey_id: uuid.UUID
    hospital_id: uuid.UUID
    patient_id: uuid.UUID | None = None
    language: str
    transcript: str
    current_state: str
    previous_state: str | None = None
    db_journey_state: str
    active_intent: str | None = None
    assistant_response: str
    next_required_information: str | None = None
    verified_action_result: dict[str, Any] | None = None
    recovery_status: dict[str, Any] | None = None
    handoff_status: dict[str, Any] | None = None
    knowledge_sources: list[KnowledgeSourceRef] = Field(default_factory=list)
    duplicate_replay: bool = False
    message_id: str | None = None
    interrupted: bool = False
    generation: int = 0
    tts_fallback_used: bool = False
    audio_format: str = "wav"
    audio_sample_rate: int = 24000
    audio_bytes_length: int = 0
    audio_base64: str | None = None
    voice_telemetry: VoiceLatencyTelemetry = Field(default_factory=VoiceLatencyTelemetry)
    conversation: ConversationResponse | None = None


class VoiceStatusResponse(BaseModel):
    """Combined conversation, recovery, and live voice interruption status."""

    conversation_status: ConversationStatusResponse
    voice_session: dict[str, Any]


class VoiceInterruptResponse(BaseModel):
    """Result of interrupting an active voice response/playback."""

    conversation_id: uuid.UUID
    interrupted: bool
    active_turn_cancelled: bool
    cancelled_generation: int
    stopped_phase: str
    reason: str
    timestamp: datetime
