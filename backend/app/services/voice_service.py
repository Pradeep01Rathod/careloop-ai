"""End-to-end CareLoop AI voice orchestration service.

Pipeline:
Patient audio -> Smallest.ai Pulse STT -> Clinical Safety Gateway ->
GPT-5 Nano ConversationController -> Authorized Hospital Tools ->
Verified Backend Response -> Smallest.ai Lightning v3.1 Pro TTS WAV audio.
"""

from __future__ import annotations

import base64
import time
import uuid

from sqlalchemy.orm import Session, sessionmaker

from app.core.auth import AuthContext
from app.core.config import Settings, get_settings
from app.core.exceptions import InvalidInputError, JourneyNotFoundError
from app.models import PatientJourney
from app.schemas.conversation import ConversationMessageRequest, ConversationStartRequest
from app.schemas.voice import (
    VoiceConversationStartRequest,
    VoiceLatencyTelemetry,
    VoiceStatusResponse,
    VoiceSynthesizeRequest,
    VoiceTurnResponse,
)
from app.services.conversation_service import ConversationService
from app.voice.audio_validation import validate_audio_payload
from app.voice.session_manager import VoiceSessionManager, get_voice_session_manager
from app.voice.smallest_client import SmallestVoiceClient, normalize_voice_language


class VoiceService:
    """Coordinates STT, existing ConversationService, TTS, and interruption safety."""

    def __init__(
        self,
        *,
        conversation_service: ConversationService | None = None,
        smallest_client: SmallestVoiceClient | None = None,
        session_manager: VoiceSessionManager | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._conversations = conversation_service or ConversationService(settings=self._settings)
        self._voice = smallest_client or SmallestVoiceClient(settings=self._settings)
        self._sessions = session_manager or get_voice_session_manager()

    async def transcribe_audio(
        self,
        audio_bytes: bytes,
        *,
        language: str = "en",
        content_type: str | None = None,
        filename: str | None = None,
        declared_format: str | None = None,
    ) -> dict[str, object]:
        lang = normalize_voice_language(language)
        validated = validate_audio_payload(
            audio_bytes,
            content_type=content_type,
            filename=filename,
            declared_format=declared_format,
            settings=self._settings,
        )
        stt_res = await self._voice.transcribe_audio(
            audio_bytes,
            language=lang,
            content_type=validated.content_type,
        )
        return {
            "provider_status": stt_res.provider_status,
            "model_used": stt_res.model_used,
            "language": stt_res.language,
            "transcript": stt_res.transcript,
            "stt_latency_ms": stt_res.latency_ms,
            "audio_format": validated.audio_format,
            "audio_bytes": validated.size_bytes,
            "audio_duration_seconds": stt_res.audio_duration_seconds or validated.duration_seconds,
            "error_code": stt_res.error_code,
        }

    async def synthesize_speech(self, payload: VoiceSynthesizeRequest) -> tuple[bytes, dict[str, object]]:
        lang = normalize_voice_language(payload.language)
        tts_res = await self._voice.synthesize_speech(
            payload.text,
            language=lang,
            voice_id=payload.voice_id,
            sample_rate=payload.sample_rate,
            output_format=payload.output_format,
        )
        meta = {
            "provider_status": tts_res.provider_status,
            "model_used": tts_res.model_used,
            "voice_id": tts_res.voice_id,
            "language": tts_res.language,
            "sample_rate": tts_res.sample_rate,
            "output_format": tts_res.output_format,
            "tts_latency_ms": tts_res.latency_ms,
            "audio_bytes": len(tts_res.audio_bytes),
            "error_code": tts_res.error_code,
        }
        return tts_res.audio_bytes, meta

    async def start_voice_conversation(
        self,
        session_factory: sessionmaker[Session],
        *,
        auth: AuthContext,
        payload: VoiceConversationStartRequest,
    ) -> VoiceTurnResponse:
        t0 = time.perf_counter()
        lang = normalize_voice_language(payload.language)
        conv_resp = await self._conversations.start_conversation(
            session_factory,
            auth=auth,
            payload=ConversationStartRequest(
                hospital_id=payload.hospital_id,
                patient_id=payload.patient_id,
                channel="VOICE",
                language=lang,
                initial_message=payload.initial_message,
                message_id=payload.message_id,
            ),
        )

        audio_bytes = b""
        tts_status = "not_called"
        tts_ms = 0.0
        tts_fallback = False
        if payload.synthesize_greeting:
            tts_res = await self._voice.synthesize_speech(
                conv_resp.assistant_response,
                language=lang,
            )
            tts_status = tts_res.provider_status
            tts_ms = tts_res.latency_ms
            if tts_res.provider_status == "ok":
                audio_bytes = tts_res.audio_bytes
            else:
                tts_fallback = True

        e2e_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return VoiceTurnResponse(
            conversation_id=conv_resp.conversation_id,
            journey_id=conv_resp.journey_id,
            hospital_id=conv_resp.hospital_id,
            patient_id=conv_resp.patient_id,
            language=lang,
            transcript=payload.initial_message or "",
            current_state=conv_resp.current_state,
            previous_state=conv_resp.previous_state,
            db_journey_state=conv_resp.db_journey_state,
            active_intent=conv_resp.active_intent,
            assistant_response=conv_resp.assistant_response,
            next_required_information=conv_resp.next_required_information,
            verified_action_result=conv_resp.verified_action_result,
            recovery_status=conv_resp.recovery_status,
            handoff_status=conv_resp.handoff_status,
            knowledge_sources=conv_resp.knowledge_sources,
            duplicate_replay=conv_resp.duplicate_replay,
            message_id=conv_resp.message_id,
            interrupted=False,
            generation=0,
            tts_fallback_used=tts_fallback,
            audio_format=self._settings.smallest_tts_output_format,
            audio_sample_rate=self._settings.smallest_tts_sample_rate,
            audio_bytes_length=len(audio_bytes),
            audio_base64=base64.b64encode(audio_bytes).decode("ascii") if audio_bytes else None,
            voice_telemetry=VoiceLatencyTelemetry(
                stt_latency_ms=0.0,
                ai_latency_ms=conv_resp.telemetry.ai_latency_ms,
                tool_latency_ms=conv_resp.telemetry.tool_latency_ms,
                tts_latency_ms=tts_ms,
                end_to_end_latency_ms=e2e_ms,
                stt_provider_status="not_called",
                ai_provider_status=conv_resp.telemetry.ai_provider_status,
                tts_provider_status=tts_status,
                model_used=conv_resp.telemetry.model_used,
                stt_model=self._settings.smallest_stt_model,
                tts_model=self._settings.smallest_tts_model,
                voice_id=self._settings.smallest_voice_id,
                prompt_tokens=conv_resp.telemetry.prompt_tokens,
                completion_tokens=conv_resp.telemetry.completion_tokens,
                total_tokens=conv_resp.telemetry.total_tokens,
            ),
            conversation=conv_resp,
        )

    async def process_voice_turn(
        self,
        session_factory: sessionmaker[Session],
        *,
        auth: AuthContext,
        conversation_id: uuid.UUID,
        audio_bytes: bytes,
        content_type: str | None = None,
        filename: str | None = None,
        declared_format: str | None = None,
        language: str | None = None,
        message_id: str | None = None,
        stream_tts: bool = False,
    ) -> VoiceTurnResponse:
        t0 = time.perf_counter()
        validated = validate_audio_payload(
            audio_bytes,
            content_type=content_type,
            filename=filename,
            declared_format=declared_format,
            settings=self._settings,
        )

        # Read persistent journey language and verify authorization up front
        with session_factory() as session:
            journey = session.get(PatientJourney, conversation_id)
            if journey is None:
                raise JourneyNotFoundError("Conversation was not found.")
            self._conversations._authorize_journey_access(auth, journey)
            persisted_lang = normalize_voice_language(journey.language or "en")

        effective_lang = normalize_voice_language(language) if language else persisted_lang
        turn_handle = await self._sessions.begin_turn(conversation_id, interrupt_previous=True)

        try:
            # 1. STT via Smallest.ai Pulse
            turn_handle.phase = "stt"
            stt_res = await self._voice.transcribe_audio(
                audio_bytes,
                language=effective_lang,
                content_type=validated.content_type,
            )
            if turn_handle.is_interrupted():
                return self._build_interrupted_response(
                    conversation_id=conversation_id,
                    auth=auth,
                    session_factory=session_factory,
                    language=effective_lang,
                    transcript=stt_res.transcript,
                    generation=turn_handle.generation,
                    stt_latency_ms=stt_res.latency_ms,
                    stt_status=stt_res.provider_status,
                    t0=t0,
                )

            if stt_res.provider_status != "ok" or not stt_res.transcript:
                fallback_msg = (
                    "I could not transcribe that audio clearly. Could you please repeat your request?"
                    if effective_lang == "en"
                    else (
                        "ದಯವಿಟ್ಟು ಕ್ಷಮಿಸಿ, ನಿಮ್ಮ ಧ್ವನಿ ಸ್ಪಷ್ಟವಾಗಿ ಕೇಳಿಸಲಿಲ್ಲ. ದಯವಿಟ್ಟು ಮತ್ತೊಮ್ಮೆ ಹೇಳಿ."
                        if effective_lang == "kn"
                        else "क्षमा करें, आपकी आवाज़ स्पष्ट नहीं थी। कृपया अपना अनुरोध दोहराएं।"
                    )
                )
                return VoiceTurnResponse(
                    conversation_id=conversation_id,
                    journey_id=conversation_id,
                    hospital_id=auth.hospital_id,
                    patient_id=auth.actor_id if auth.actor_type == "PATIENT" else None,
                    language=effective_lang,
                    transcript="",
                    current_state="INTENT_DISCOVERY",
                    db_journey_state="INTENT_CAPTURED",
                    assistant_response=fallback_msg,
                    tts_fallback_used=True,
                    generation=turn_handle.generation,
                    voice_telemetry=VoiceLatencyTelemetry(
                        stt_latency_ms=stt_res.latency_ms,
                        end_to_end_latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                        stt_provider_status=stt_res.provider_status,
                        stt_model=self._settings.smallest_stt_model,
                        tts_model=self._settings.smallest_tts_model,
                        voice_id=self._settings.smallest_voice_id,
                    ),
                )

            # 2. Clinical Safety Gateway -> GPT-5 Nano -> Typed Tools -> Verified Backend Response
            turn_handle.phase = "conversation_controller"
            conv_resp = await self._conversations.process_message(
                session_factory,
                auth=auth,
                conversation_id=conversation_id,
                payload=ConversationMessageRequest(
                    message=stt_res.transcript,
                    message_id=message_id,
                ),
            )
            turn_handle.mutation_committed = conv_resp.verified_action_result is not None

            if turn_handle.is_interrupted():
                return self._build_interrupted_response(
                    conversation_id=conversation_id,
                    auth=auth,
                    session_factory=session_factory,
                    language=effective_lang,
                    transcript=stt_res.transcript,
                    generation=turn_handle.generation,
                    stt_latency_ms=stt_res.latency_ms,
                    stt_status=stt_res.provider_status,
                    t0=t0,
                    conv_resp=conv_resp,
                )

            # 3. Synthesize verified response via Smallest.ai Lightning v3.1 Pro (meher, 24000Hz WAV)
            turn_handle.phase = "tts"
            if stream_tts:
                tts_res = await self._voice.synthesize_streaming_wav(
                    conv_resp.assistant_response,
                    language=effective_lang,
                    cancel_event=turn_handle.cancel_event,
                )
            else:
                tts_res = await self._voice.synthesize_speech(
                    conv_resp.assistant_response,
                    language=effective_lang,
                )

            if turn_handle.is_interrupted() or tts_res.provider_status == "cancelled":
                return self._build_interrupted_response(
                    conversation_id=conversation_id,
                    auth=auth,
                    session_factory=session_factory,
                    language=effective_lang,
                    transcript=stt_res.transcript,
                    generation=turn_handle.generation,
                    stt_latency_ms=stt_res.latency_ms,
                    stt_status=stt_res.provider_status,
                    t0=t0,
                    conv_resp=conv_resp,
                    tts_latency_ms=tts_res.latency_ms,
                )

            tts_ok = tts_res.provider_status == "ok" and len(tts_res.audio_bytes) > 0
            e2e_ms = round((time.perf_counter() - t0) * 1000.0, 2)

            return VoiceTurnResponse(
                conversation_id=conv_resp.conversation_id,
                journey_id=conv_resp.journey_id,
                hospital_id=conv_resp.hospital_id,
                patient_id=conv_resp.patient_id,
                language=effective_lang,
                transcript=stt_res.transcript,
                current_state=conv_resp.current_state,
                previous_state=conv_resp.previous_state,
                db_journey_state=conv_resp.db_journey_state,
                active_intent=conv_resp.active_intent,
                assistant_response=conv_resp.assistant_response,
                next_required_information=conv_resp.next_required_information,
                verified_action_result=conv_resp.verified_action_result,
                recovery_status=conv_resp.recovery_status,
                handoff_status=conv_resp.handoff_status,
                duplicate_replay=conv_resp.duplicate_replay,
                message_id=conv_resp.message_id,
                interrupted=False,
                generation=turn_handle.generation,
                tts_fallback_used=not tts_ok,
                audio_format=tts_res.output_format,
                audio_sample_rate=tts_res.sample_rate,
                audio_bytes_length=len(tts_res.audio_bytes) if tts_ok else 0,
                audio_base64=(
                    base64.b64encode(tts_res.audio_bytes).decode("ascii")
                    if tts_ok
                    else None
                ),
                voice_telemetry=VoiceLatencyTelemetry(
                    stt_latency_ms=stt_res.latency_ms,
                    ai_latency_ms=conv_resp.telemetry.ai_latency_ms,
                    tool_latency_ms=conv_resp.telemetry.tool_latency_ms,
                    tts_latency_ms=tts_res.latency_ms,
                    end_to_end_latency_ms=e2e_ms,
                    stt_provider_status=stt_res.provider_status,
                    ai_provider_status=conv_resp.telemetry.ai_provider_status,
                    tts_provider_status=tts_res.provider_status,
                    model_used=conv_resp.telemetry.model_used,
                    stt_model=stt_res.model_used,
                    tts_model=tts_res.model_used,
                    voice_id=tts_res.voice_id,
                    prompt_tokens=conv_resp.telemetry.prompt_tokens,
                    completion_tokens=conv_resp.telemetry.completion_tokens,
                    total_tokens=conv_resp.telemetry.total_tokens,
                ),
                conversation=conv_resp,
            )
        finally:
            await self._sessions.finish_turn(turn_handle)

    def _build_interrupted_response(
        self,
        *,
        conversation_id: uuid.UUID,
        auth: AuthContext,
        session_factory: sessionmaker[Session],
        language: str,
        transcript: str,
        generation: int,
        stt_latency_ms: float,
        stt_status: str,
        t0: float,
        conv_resp=None,
        tts_latency_ms: float = 0.0,
    ) -> VoiceTurnResponse:
        if conv_resp is None:
            conv_resp = self._conversations.get_conversation(
                session_factory, auth=auth, conversation_id=conversation_id
            )
        return VoiceTurnResponse(
            conversation_id=conv_resp.conversation_id,
            journey_id=conv_resp.journey_id,
            hospital_id=conv_resp.hospital_id,
            patient_id=conv_resp.patient_id,
            language=language,
            transcript=transcript,
            current_state=conv_resp.current_state,
            previous_state=conv_resp.previous_state,
            db_journey_state=conv_resp.db_journey_state,
            active_intent=conv_resp.active_intent,
            assistant_response="Voice output interrupted by patient.",
            next_required_information=conv_resp.next_required_information,
            verified_action_result=conv_resp.verified_action_result,
            recovery_status=conv_resp.recovery_status,
            handoff_status=conv_resp.handoff_status,
            knowledge_sources=conv_resp.knowledge_sources,
            duplicate_replay=conv_resp.duplicate_replay,
            message_id=conv_resp.message_id,
            interrupted=True,
            generation=generation,
            tts_fallback_used=False,
            audio_bytes_length=0,
            audio_base64=None,
            voice_telemetry=VoiceLatencyTelemetry(
                stt_latency_ms=stt_latency_ms,
                ai_latency_ms=conv_resp.telemetry.ai_latency_ms,
                tool_latency_ms=conv_resp.telemetry.tool_latency_ms,
                tts_latency_ms=tts_latency_ms,
                end_to_end_latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                stt_provider_status=stt_status,
                ai_provider_status=conv_resp.telemetry.ai_provider_status,
                tts_provider_status="cancelled",
                model_used=conv_resp.telemetry.model_used,
                stt_model=self._settings.smallest_stt_model,
                tts_model=self._settings.smallest_tts_model,
                voice_id=self._settings.smallest_voice_id,
                prompt_tokens=conv_resp.telemetry.prompt_tokens,
                completion_tokens=conv_resp.telemetry.completion_tokens,
                total_tokens=conv_resp.telemetry.total_tokens,
            ),
            conversation=conv_resp,
        )

    async def interrupt_conversation(
        self,
        session_factory: sessionmaker[Session],
        *,
        auth: AuthContext,
        conversation_id: uuid.UUID,
        reason: str = "patient_barge_in",
    ) -> dict[str, object]:
        # Verify caller is authorized for this conversation before interrupting
        self._conversations.get_conversation_status(
            session_factory, auth=auth, conversation_id=conversation_id
        )
        return await self._sessions.interrupt(conversation_id, reason=reason)

    async def get_voice_status(
        self,
        session_factory: sessionmaker[Session],
        *,
        auth: AuthContext,
        conversation_id: uuid.UUID,
    ) -> VoiceStatusResponse:
        conv_status = self._conversations.get_conversation_status(
            session_factory, auth=auth, conversation_id=conversation_id
        )
        voice_session = await self._sessions.get_status(conversation_id)
        return VoiceStatusResponse(
            conversation_status=conv_status,
            voice_session=voice_session,
        )
