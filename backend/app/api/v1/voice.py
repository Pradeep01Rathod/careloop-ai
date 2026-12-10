"""Authenticated CareLoop AI voice APIs (STT, TTS, voice turn, status, streaming & interruption)."""

from __future__ import annotations

import asyncio
import base64
import json
from typing import Literal
import uuid

from fastapi import (
    APIRouter,
    Depends,
    Header,
    Query,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session, sessionmaker

from app.core.auth import (
    AuthContext,
    get_current_auth_context,
    resolve_auth_context_from_token,
)
from app.core.config import Settings, get_settings
from app.core.exceptions import CareLoopError, InvalidInputError, UnauthenticatedError
from app.core.fault_injection import active_fault_scope, parse_fault_header
from app.db.base import utc_now
from app.db.session import clear_active_tenant_context, get_db_session_factory
from app.models import PatientJourney
from app.schemas.conversation import ConversationMessageRequest
from app.schemas.voice import (
    VoiceConversationStartRequest,
    VoiceInterruptResponse,
    VoiceStatusResponse,
    VoiceSynthesizeMetadata,
    VoiceSynthesizeRequest,
    VoiceTranscribeResponse,
    VoiceTurnResponse,
)
from app.services.voice_service import VoiceService
from app.voice.audio_validation import pcm16_to_wav, validate_audio_payload
from app.voice.smallest_client import SmallestVoiceClient, normalize_voice_language

router = APIRouter(prefix="/api/v1/voice", tags=["Voice Receptionist (Smallest.ai)"])
_voice_service = VoiceService()


async def _extract_audio_payload(
    request: Request,
    *,
    query_format: str | None = None,
    query_language: str | None = None,
    query_message_id: str | None = None,
) -> tuple[bytes, str | None, str | None, str | None, str | None]:
    """Extract raw audio bytes from binary audio body or JSON base64 payload."""
    content_type = request.headers.get("content-type", "")
    mime_main = content_type.split(";")[0].strip().lower()

    if mime_main == "application/json":
        try:
            body = await request.json()
        except Exception as exc:
            raise InvalidInputError("Invalid JSON request body.") from exc
        if not isinstance(body, dict) or not body.get("audio_base64"):
            raise InvalidInputError("JSON voice request must include 'audio_base64'.")
        try:
            raw_bytes = base64.b64decode(str(body["audio_base64"]), validate=True)
        except Exception as exc:
            raise InvalidInputError("Invalid base64 encoding in 'audio_base64'.") from exc
        fmt = body.get("audio_format") or query_format
        lang = body.get("language") or query_language
        msg_id = body.get("message_id") or query_message_id
        return raw_bytes, None, fmt, lang, msg_id

    raw_bytes = await request.body()
    return raw_bytes, content_type or None, query_format, query_language, query_message_id


@router.post(
    "/transcribe",
    response_model=VoiceTranscribeResponse,
    status_code=status.HTTP_200_OK,
    summary="Transcribe patient audio using Smallest.ai Pulse STT",
)
async def transcribe_audio(
    request: Request,
    language: str = Query(default="en", min_length=2, max_length=16),
    audio_format: str | None = Query(default=None, alias="format"),
    auth: AuthContext = Depends(get_current_auth_context),
) -> VoiceTranscribeResponse:
    _ = auth  # Authenticated session required
    raw_bytes, content_type, fmt, lang_override, _ = await _extract_audio_payload(
        request, query_format=audio_format, query_language=language
    )
    res = await _voice_service.transcribe_audio(
        raw_bytes,
        language=lang_override or language,
        content_type=content_type,
        declared_format=fmt,
    )
    return VoiceTranscribeResponse(**res)


@router.post(
    "/synthesize",
    status_code=status.HTTP_200_OK,
    summary="Synthesize receptionist speech using Smallest.ai Lightning v3.1 Pro (meher, 24000Hz WAV)",
)
async def synthesize_speech(
    payload: VoiceSynthesizeRequest,
    response_format: Literal["wav", "json"] = Query(default="wav"),
    auth: AuthContext = Depends(get_current_auth_context),
) -> Response:
    _ = auth
    audio_bytes, meta = await _voice_service.synthesize_speech(payload)
    if response_format == "json":
        return Response(
            content=VoiceSynthesizeMetadata(
                **meta,
                audio_base64=base64.b64encode(audio_bytes).decode("ascii")
                if audio_bytes
                else None,
            ).model_dump_json(),
            media_type="application/json",
        )

    if meta["provider_status"] != "ok" or not audio_bytes:
        return Response(
            content=json.dumps(
                {
                    "error": {
                        "code": meta.get("error_code") or "TTS_UNAVAILABLE",
                        "message": "Speech synthesis failed; fallback to text response.",
                        "details": {"provider_status": meta["provider_status"]},
                    }
                }
            ),
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            media_type="application/json",
        )

    return Response(
        content=audio_bytes,
        media_type="audio/wav",
        headers={
            "X-CareLoop-TTS-Model": str(meta["model_used"]),
            "X-CareLoop-TTS-Voice": str(meta["voice_id"]),
            "X-CareLoop-TTS-Latency-Ms": str(meta["tts_latency_ms"]),
            "X-CareLoop-Audio-Sample-Rate": str(meta["sample_rate"]),
        },
    )


@router.post(
    "/synthesize/stream",
    status_code=status.HTTP_200_OK,
    summary="Stream TTS audio chunks from Smallest.ai WebSocket TTS",
)
async def synthesize_speech_stream(
    payload: VoiceSynthesizeRequest,
    auth: AuthContext = Depends(get_current_auth_context),
    settings: Settings = Depends(get_settings),
) -> StreamingResponse:
    _ = auth
    lang = normalize_voice_language(payload.language)
    client = SmallestVoiceClient(settings)

    async def _chunk_iter():
        async for chunk in client.stream_tts_chunks(
            payload.text,
            language=lang,
            voice_id=payload.voice_id,
            sample_rate=payload.sample_rate,
        ):
            if chunk.audio_bytes:
                yield chunk.audio_bytes

    return StreamingResponse(
        _chunk_iter(),
        media_type="application/octet-stream",
        headers={
            "X-CareLoop-TTS-Stream": "smallest_ws_pcm16",
            "X-CareLoop-Audio-Sample-Rate": str(payload.sample_rate),
        },
    )


@router.post(
    "/conversations",
    response_model=VoiceTurnResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Start a persistent authenticated voice conversation",
)
async def start_voice_conversation(
    payload: VoiceConversationStartRequest | None = None,
    fault_header: str | None = Header(default=None, alias="X-CareLoop-Fault"),
    auth: AuthContext = Depends(get_current_auth_context),
    settings: Settings = Depends(get_settings),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> VoiceTurnResponse:
    faults = parse_fault_header(fault_header, auth=auth, settings=settings)
    effective = payload or VoiceConversationStartRequest()
    with active_fault_scope(faults):
        return await _voice_service.start_voice_conversation(
            session_factory, auth=auth, payload=effective
        )


@router.post(
    "/conversations/{conversation_id}/turn",
    response_model=VoiceTurnResponse,
    status_code=status.HTTP_200_OK,
    summary="Process an end-to-end voice turn: Audio -> STT -> Safety -> GPT-5 Nano -> Tools -> TTS",
)
async def process_voice_turn(
    conversation_id: uuid.UUID,
    request: Request,
    language: str | None = Query(default=None, min_length=2, max_length=16),
    audio_format: str | None = Query(default=None, alias="format"),
    message_id: str | None = Query(default=None, min_length=1, max_length=128),
    stream_tts: bool = Query(default=False),
    fault_header: str | None = Header(default=None, alias="X-CareLoop-Fault"),
    auth: AuthContext = Depends(get_current_auth_context),
    settings: Settings = Depends(get_settings),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> VoiceTurnResponse:
    faults = parse_fault_header(fault_header, auth=auth, settings=settings)
    raw_bytes, content_type, fmt, lang_override, msg_id = await _extract_audio_payload(
        request,
        query_format=audio_format,
        query_language=language,
        query_message_id=message_id,
    )
    with active_fault_scope(faults):
        return await _voice_service.process_voice_turn(
            session_factory,
            auth=auth,
            conversation_id=conversation_id,
            audio_bytes=raw_bytes,
            content_type=content_type,
            declared_format=fmt,
            language=lang_override,
            message_id=msg_id,
            stream_tts=stream_tts,
        )


@router.get(
    "/conversations/{conversation_id}/status",
    response_model=VoiceStatusResponse,
    status_code=status.HTTP_200_OK,
    summary="Retrieve conversation, recovery, handoff, and live voice interruption status",
)
async def get_voice_conversation_status(
    conversation_id: uuid.UUID,
    auth: AuthContext = Depends(get_current_auth_context),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> VoiceStatusResponse:
    return await _voice_service.get_voice_status(
        session_factory, auth=auth, conversation_id=conversation_id
    )


@router.post(
    "/conversations/{conversation_id}/interrupt",
    response_model=VoiceInterruptResponse,
    status_code=status.HTTP_200_OK,
    summary="Interrupt active voice synthesis/playback and prevent stale responses",
)
async def interrupt_voice_conversation(
    conversation_id: uuid.UUID,
    reason: str = Query(default="patient_barge_in", min_length=2, max_length=64),
    auth: AuthContext = Depends(get_current_auth_context),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> VoiceInterruptResponse:
    res = await _voice_service.interrupt_conversation(
        session_factory,
        auth=auth,
        conversation_id=conversation_id,
        reason=reason,
    )
    return VoiceInterruptResponse(**res, timestamp=utc_now())


@router.get(
    "/capabilities",
    status_code=status.HTTP_200_OK,
    summary="Verify Smallest.ai voice and language compatibility",
)
async def get_voice_capabilities(
    auth: AuthContext = Depends(get_current_auth_context),
    settings: Settings = Depends(get_settings),
) -> dict[str, object]:
    auth.require_permission("recovery:read")
    client = SmallestVoiceClient(settings)
    cap = await client.verify_capabilities()
    return {
        "verified": cap.verified,
        "stt_model": cap.stt_model,
        "tts_model": cap.tts_model,
        "voice_id": cap.voice_id,
        "voice_found": cap.voice_found,
        "voice_languages": list(cap.voice_languages),
        "supported_careloop_languages": list(cap.supported_careloop_languages),
        "sample_rate": cap.sample_rate,
        "output_format": cap.output_format,
        "latency_ms": cap.latency_ms,
        "note": cap.note,
    }


@router.post(
    "/verify",
    status_code=status.HTTP_200_OK,
    summary="Run bounded live Smallest.ai STT/TTS verification and cache readiness",
)
async def verify_voice_integration(
    auth: AuthContext = Depends(get_current_auth_context),
    settings: Settings = Depends(get_settings),
) -> dict[str, object]:
    auth.require_permission("recovery:read")
    client = SmallestVoiceClient(settings)
    rec = await client.verify_integration()
    return {
        "verified": rec.verified,
        "status": rec.status,
        "stt_model": rec.stt_model,
        "tts_model": rec.tts_model,
        "voice_id": rec.voice_id,
        "verified_languages": list(rec.verified_languages),
        "verified_at": rec.verified_at.isoformat() if rec.verified_at else None,
        "latency_ms": rec.latency_ms,
        "ttl_seconds": settings.smallest_readiness_ttl_seconds,
        "note": rec.note,
    }


def _authenticate_ws(
    websocket: WebSocket,
    *,
    settings: Settings,
    session_factory: sessionmaker[Session],
) -> AuthContext:
    auth_header = websocket.headers.get("authorization")
    token = websocket.query_params.get("token")
    if auth_header:
        scheme, _, bearer_tok = auth_header.partition(" ")
        if scheme.lower() == "bearer" and bearer_tok.strip():
            token = bearer_tok.strip()
    if not token:
        raise UnauthenticatedError("Missing WebSocket bearer token.")
    return resolve_auth_context_from_token(
        token, settings=settings, session_factory=session_factory
    )


@router.websocket("/conversations/{conversation_id}/stream")
async def voice_conversation_websocket(
    websocket: WebSocket,
    conversation_id: uuid.UUID,
) -> None:
    """Streaming voice WebSocket supporting chunked TTS playback and instant barge-in interruption."""
    settings = get_settings()
    app_overrides = websocket.app.dependency_overrides
    sf_provider = app_overrides.get(get_db_session_factory, get_db_session_factory)
    session_factory: sessionmaker[Session] = sf_provider()

    try:
        auth = _authenticate_ws(
            websocket, settings=settings, session_factory=session_factory
        )
        _voice_service._conversations.get_conversation_status(
            session_factory, auth=auth, conversation_id=conversation_id
        )
    except CareLoopError as exc:
        await websocket.close(code=4401 if exc.status_code == 401 else 4403)
        return

    await websocket.accept()
    active_task: asyncio.Task[None] | None = None

    async def _run_streaming_turn(frame: dict[str, object]) -> None:
        try:
            raw_b64 = str(frame.get("audio_base64") or "")
            raw_bytes = base64.b64decode(raw_b64, validate=True)
            fmt = str(frame.get("audio_format") or "wav")
            msg_id = str(frame["message_id"]) if frame.get("message_id") else None
            validated = validate_audio_payload(
                raw_bytes, declared_format=fmt, settings=settings
            )
            with session_factory() as s:
                j = s.get(PatientJourney, conversation_id)
                lang = normalize_voice_language((j.language if j else None) or "en")

            turn_handle = await _voice_service._sessions.begin_turn(
                conversation_id, interrupt_previous=True
            )
            try:
                stt_res = await _voice_service._voice.transcribe_audio(
                    raw_bytes, language=lang, content_type=validated.content_type
                )
                if turn_handle.is_interrupted():
                    await websocket.send_json(
                        {"type": "interrupted", "generation": turn_handle.generation}
                    )
                    return

                await websocket.send_json(
                    {
                        "type": "transcript",
                        "generation": turn_handle.generation,
                        "transcript": stt_res.transcript,
                        "stt_latency_ms": stt_res.latency_ms,
                    }
                )
                if stt_res.provider_status != "ok" or not stt_res.transcript:
                    await websocket.send_json(
                        {
                            "type": "error",
                            "code": stt_res.error_code or "STT_FAILED",
                        }
                    )
                    return

                conv_resp = await _voice_service._conversations.process_message(
                    session_factory,
                    auth=auth,
                    conversation_id=conversation_id,
                    payload=ConversationMessageRequest(
                        message=stt_res.transcript, message_id=msg_id
                    ),
                )
                if turn_handle.is_interrupted():
                    await websocket.send_json(
                        {"type": "interrupted", "generation": turn_handle.generation}
                    )
                    return

                await websocket.send_json(
                    {
                        "type": "controller_result",
                        "generation": turn_handle.generation,
                        "current_state": conv_resp.current_state,
                        "assistant_response": conv_resp.assistant_response,
                        "verified_action_result": conv_resp.verified_action_result,
                    }
                )

                pcm_chunks: list[bytes] = []
                async for chunk in _voice_service._voice.stream_tts_chunks(
                    conv_resp.assistant_response,
                    language=lang,
                    cancel_event=turn_handle.cancel_event,
                ):
                    if turn_handle.is_interrupted():
                        await websocket.send_json(
                            {"type": "interrupted", "generation": turn_handle.generation}
                        )
                        return
                    if chunk.audio_bytes:
                        pcm_chunks.append(chunk.audio_bytes)
                        await websocket.send_json(
                            {
                                "type": "tts_chunk",
                                "generation": turn_handle.generation,
                                "chunk_index": chunk.chunk_index,
                                "audio_base64": base64.b64encode(chunk.audio_bytes).decode(
                                    "ascii"
                                ),
                            }
                        )

                await websocket.send_json(
                    {
                        "type": "complete",
                        "generation": turn_handle.generation,
                        "total_pcm_bytes": sum(len(c) for c in pcm_chunks),
                        "wav_header_ready": bool(pcm_chunks and pcm16_to_wav(b"".join(pcm_chunks))),
                    }
                )
            finally:
                await _voice_service._sessions.finish_turn(turn_handle)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            try:
                await websocket.send_json(
                    {"type": "error", "code": type(exc).__name__}
                )
            except Exception:
                pass

    try:
        while True:
            frame = await websocket.receive_json()
            msg_type = str(frame.get("type") or "").lower()
            if msg_type == "interrupt":
                res = await _voice_service.interrupt_conversation(
                    session_factory,
                    auth=auth,
                    conversation_id=conversation_id,
                    reason=str(frame.get("reason") or "ws_barge_in"),
                )
                if active_task is not None and not active_task.done():
                    active_task.cancel()
                await websocket.send_json({"type": "interrupted", **res})
            elif msg_type == "audio":
                if active_task is not None and not active_task.done():
                    await _voice_service._sessions.interrupt(
                        conversation_id, reason="superseded_by_ws_audio"
                    )
                    active_task.cancel()
                active_task = asyncio.create_task(_run_streaming_turn(frame))
            else:
                await websocket.send_json(
                    {"type": "error", "code": "UNSUPPORTED_WS_MESSAGE_TYPE"}
                )
    except WebSocketDisconnect:
        if active_task is not None and not active_task.done():
            active_task.cancel()
    finally:
        clear_active_tenant_context()
