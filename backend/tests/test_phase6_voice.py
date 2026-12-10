"""Phase 6 mocked voice pipeline, audio validation, safety fallback, and interruption tests.

Uses deterministic mocked STT/TTS and mocked OpenAI against an isolated temporary
PostgreSQL schema (`careloop_test_p6_<uuid>`). Never mutates `public`.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import AsyncIterator, Generator
import io
from pathlib import Path
import struct
import time
import uuid
import wave

from alembic import command
from alembic.config import Config as AlembicConfig
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.ai.openai_client import AIModelIntentOutput, IntentExtractionResult
from app.api.v1 import voice as voice_router
from app.core.auth import create_synthetic_demo_token
from app.core.config import get_settings
from app.db.seed import HOSPITAL_CODE, seed_synthetic_hospital
from app.db.session import get_db_session_factory, normalize_database_url
from app.main import create_app
from app.models import Appointment, Hospital, Patient, StaffProfile
from app.services.conversation_service import ConversationService
from app.services.voice_service import VoiceService
from app.voice.audio_validation import pcm16_to_wav
from app.voice.session_manager import VoiceSessionManager
from app.voice.smallest_client import (
    STTResult,
    SmallestCapabilityInfo,
    TTSResult,
    TTSStreamChunk,
    normalize_voice_language,
)
from app.workers.recovery_worker import RecoveryWorker

_BACKEND_DIR = Path(__file__).resolve().parents[1]


def _make_wav_bytes(duration_seconds: float = 0.5, sample_rate: int = 24000) -> bytes:
    nframes = int(duration_seconds * sample_rate)
    pcm = struct.pack("<" + "h" * nframes, *([0] * nframes))
    return pcm16_to_wav(pcm, sample_rate=sample_rate, channels=1, sample_width=2)


class ScriptedMockOpenAI:
    async def extract_intent(
        self,
        *,
        user_message: str,
        current_state: str,
        active_intent: str | None,
        has_pending_confirmation: bool,
        safe_context_summary: str,
    ) -> IntentExtractionResult:
        low = user_message.lower().strip()
        if "book" in low or "appointment" in low:
            dept = "Cardiology" if "cardio" in low else None
            parsed = AIModelIntentOutput(
                intent="BOOK_APPOINTMENT", confidence=0.95, department_hint=dept
            )
        elif "cardio" in low:
            parsed = AIModelIntentOutput(
                intent="FIND_DEPARTMENT", confidence=0.9, department_hint="Cardiology"
            )
        elif "status" in low or "check" in low:
            parsed = AIModelIntentOutput(intent="CHECK_ACTION_STATUS", confidence=0.95)
        elif low in {"yes", "confirm", "yes please confirm"}:
            parsed = AIModelIntentOutput(
                intent=active_intent or "BOOK_APPOINTMENT",
                confidence=0.98,
                confirmation_decision="confirm",
            )
        else:
            parsed = AIModelIntentOutput(
                intent=active_intent or "UNKNOWN", confidence=0.8
            )
        return IntentExtractionResult(
            provider_status="ok",
            model_used="gpt-5-nano-mocked",
            latency_ms=1.2,
            prompt_tokens=30,
            completion_tokens=10,
            total_tokens=40,
            parsed=parsed,
        )


class ScriptedMockSmallestClient:
    """Deterministic STT/TTS mock supporting simulated timeouts and slow streams."""

    def __init__(self) -> None:
        self.transcripts: list[str] = []
        self.tts_mode: str = "ok"  # ok | timeout | slow_stream
        self.tts_calls: list[dict] = []
        self.stt_calls: list[dict] = []
        self.stream_started_event = None

    async def verify_capabilities(self) -> SmallestCapabilityInfo:
        return SmallestCapabilityInfo(
            verified=True,
            stt_model="pulse",
            tts_model="lightning_v3.1_pro",
            voice_id="meher",
            voice_found=True,
            voice_languages=("english", "hindi", "kannada"),
            supported_careloop_languages=("en", "kn", "hi"),
            sample_rate=24000,
            output_format="wav",
            latency_ms=2.0,
            note="Mocked capability verification.",
        )

    async def transcribe_audio(
        self,
        audio_bytes: bytes,
        *,
        language: str = "en",
        content_type: str = "audio/wav",
        timeout_seconds: float | None = None,
    ) -> STTResult:
        lang = normalize_voice_language(language)
        self.stt_calls.append({"language": lang, "bytes": len(audio_bytes)})
        text = self.transcripts.pop(0) if self.transcripts else "Hello"
        return STTResult(
            provider_status="ok",
            model_used="pulse",
            language=lang,
            transcript=text,
            latency_ms=4.5,
            audio_duration_seconds=0.5,
        )

    async def synthesize_speech(
        self,
        text: str,
        *,
        language: str = "en",
        voice_id: str | None = None,
        sample_rate: int | None = None,
        output_format: str | None = None,
        timeout_seconds: float | None = None,
    ) -> TTSResult:
        lang = normalize_voice_language(language)
        self.tts_calls.append({"text": text, "language": lang})
        if self.tts_mode == "timeout":
            return TTSResult(
                provider_status="timeout",
                model_used="lightning_v3.1_pro",
                voice_id=voice_id or "meher",
                language=lang,
                sample_rate=sample_rate or 24000,
                output_format=output_format or "wav",
                audio_bytes=b"",
                latency_ms=25.0,
                error_code="SMALLEST_TTS_TIMEOUT",
            )
        wav_data = _make_wav_bytes(0.4, sample_rate=sample_rate or 24000)
        return TTSResult(
            provider_status="ok",
            model_used="lightning_v3.1_pro",
            voice_id=voice_id or "meher",
            language=lang,
            sample_rate=sample_rate or 24000,
            output_format=output_format or "wav",
            audio_bytes=wav_data,
            latency_ms=6.5,
        )

    async def stream_tts_chunks(
        self,
        text: str,
        *,
        language: str = "en",
        voice_id: str | None = None,
        sample_rate: int | None = None,
        cancel_event: asyncio.Event | None = None,
        timeout_seconds: float | None = None,
    ) -> AsyncIterator[TTSStreamChunk]:
        self.tts_calls.append({"text": text, "language": language, "stream": True})
        if self.stream_started_event is not None:
            self.stream_started_event.set()
        for idx in range(1, 12):
            if cancel_event is not None and cancel_event.is_set():
                return
            if self.tts_mode == "slow_stream":
                if cancel_event is not None:
                    try:
                        await asyncio.wait_for(cancel_event.wait(), timeout=1.0)
                        return
                    except asyncio.TimeoutError:
                        pass
                else:
                    await asyncio.sleep(1.0)
            if cancel_event is not None and cancel_event.is_set():
                return
            yield TTSStreamChunk(
                chunk_index=idx,
                audio_bytes=b"\x00\x01" * 480,
                sample_rate=sample_rate or 24000,
                is_final=False,
            )
        yield TTSStreamChunk(
            chunk_index=6, audio_bytes=b"", sample_rate=sample_rate or 24000, is_final=True
        )

    async def synthesize_streaming_wav(
        self,
        text: str,
        *,
        language: str = "en",
        cancel_event: asyncio.Event | None = None,
        timeout_seconds: float | None = None,
    ) -> TTSResult:
        pcm_parts: list[bytes] = []
        async for chunk in self.stream_tts_chunks(
            text, language=language, cancel_event=cancel_event
        ):
            if cancel_event is not None and cancel_event.is_set():
                return TTSResult(
                    provider_status="cancelled",
                    model_used="lightning_v3.1_pro",
                    voice_id="meher",
                    language=language,
                    sample_rate=24000,
                    output_format="wav",
                    audio_bytes=b"",
                    latency_ms=10.0,
                    error_code="VOICE_TURN_INTERRUPTED",
                )
            if chunk.audio_bytes:
                pcm_parts.append(chunk.audio_bytes)
        if cancel_event is not None and cancel_event.is_set():
            return TTSResult(
                provider_status="cancelled",
                model_used="lightning_v3.1_pro",
                voice_id="meher",
                language=language,
                sample_rate=24000,
                output_format="wav",
                audio_bytes=b"",
                latency_ms=10.0,
                error_code="VOICE_TURN_INTERRUPTED",
            )
        return TTSResult(
            provider_status="ok",
            model_used="lightning_v3.1_pro",
            voice_id="meher",
            language=language,
            sample_rate=24000,
            output_format="wav",
            audio_bytes=pcm16_to_wav(b"".join(pcm_parts), sample_rate=24000),
            latency_ms=12.0,
        )


def _make_alembic_config(schema_name: str, db_url: str) -> AlembicConfig:
    cfg = AlembicConfig(str(_BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(_BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    cfg.cmd_opts = type("CmdOpts", (), {"x": [f"schema={schema_name}"]})()
    return cfg


@pytest.fixture(scope="module")
def phase6_env() -> Generator[dict[str, object], None, None]:
    settings = get_settings()
    if not settings.is_database_configured or settings.database_url is None:
        pytest.skip("DATABASE_URL is not configured.")

    db_url = normalize_database_url(settings.database_url.get_secret_value())
    schema_name = f"careloop_test_p6_{uuid.uuid4().hex[:10]}"

    admin_engine = create_engine(
        db_url, poolclass=NullPool, connect_args={"connect_timeout": 10}
    )
    try:
        with admin_engine.connect() as conn:
            conn.execute(text("SELECT 1"))
            conn.execute(text(f'CREATE SCHEMA "{schema_name}"'))
            conn.commit()
    except Exception as exc:
        admin_engine.dispose()
        pytest.skip(f"PostgreSQL unreachable: {type(exc).__name__}")

    alembic_cfg = _make_alembic_config(schema_name, db_url)
    test_engine: Engine | None = None
    orig_voice_srv = voice_router._voice_service
    try:
        command.upgrade(alembic_cfg, "head")
        test_engine = create_engine(
            db_url,
            pool_size=6,
            max_overflow=4,
            pool_timeout=15,
            pool_pre_ping=True,
            connect_args={"connect_timeout": 10},
        )

        @event.listens_for(test_engine, "connect")
        def _set_search_path(dbapi_conn, _conn_record) -> None:
            cursor = dbapi_conn.cursor()
            cursor.execute(f'SET search_path TO "{schema_name}", extensions, public')
            cursor.close()
            dbapi_conn.commit()

        factory = sessionmaker(
            bind=test_engine,
            class_=Session,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
        )
        with factory() as s:
            seed_synthetic_hospital(s)

        mock_ai = ScriptedMockOpenAI()
        mock_smallest = ScriptedMockSmallestClient()
        conv_service = ConversationService(openai_client=mock_ai)
        session_mgr = VoiceSessionManager()
        voice_router._voice_service = VoiceService(
            conversation_service=conv_service,
            smallest_client=mock_smallest,
            session_manager=session_mgr,
        )

        app = create_app()
        app.dependency_overrides[get_db_session_factory] = lambda: factory

        with factory() as s:
            hosp = s.execute(
                select(Hospital).where(Hospital.code == HOSPITAL_CODE)
            ).scalar_one()
            staff = s.execute(
                select(StaffProfile).where(
                    StaffProfile.hospital_id == hosp.id,
                    StaffProfile.staff_code == "STF-SYN-001",
                )
            ).scalar_one()
            patients = list(
                s.execute(
                    select(Patient)
                    .where(Patient.hospital_id == hosp.id)
                    .order_by(Patient.mrn.asc())
                )
                .scalars()
                .all()
            )

        staff_tok = create_synthetic_demo_token(
            settings, hospital_id=hosp.id, actor_type="STAFF", actor_id=staff.id
        )
        p0_tok = create_synthetic_demo_token(
            settings, hospital_id=hosp.id, actor_type="PATIENT", actor_id=patients[0].id
        )

        yield {
            "factory": factory,
            "app": app,
            "client": TestClient(app),
            "mock_smallest": mock_smallest,
            "session_mgr": session_mgr,
            "hosp_id": hosp.id,
            "patients": patients,
            "staff_headers": {"Authorization": f"Bearer {staff_tok}"},
            "p0_headers": {"Authorization": f"Bearer {p0_tok}"},
            "p0_tok": p0_tok,
        }
    finally:
        voice_router._voice_service = orig_voice_srv
        if test_engine is not None:
            test_engine.dispose()
        with admin_engine.connect() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE'))
            conn.commit()
        admin_engine.dispose()


def test_voice_auth_and_audio_validation_rejections(phase6_env: dict) -> None:
    client: TestClient = phase6_env["client"]
    p0_headers: dict = phase6_env["p0_headers"]
    wav_bytes = _make_wav_bytes(0.4)

    # Unauthenticated requests fail closed (401)
    assert (
        client.post(
            "/api/v1/voice/transcribe",
            content=wav_bytes,
            headers={"Content-Type": "audio/wav"},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/v1/voice/synthesize",
            json={"text": "Hello", "language": "en"},
        ).status_code
        == 401
    )

    # Empty audio rejected (422)
    r_empty = client.post(
        "/api/v1/voice/transcribe",
        content=b"",
        headers={**p0_headers, "Content-Type": "audio/wav"},
    )
    assert r_empty.status_code == 422

    # Non-audio / PDF payload rejected (422)
    r_pdf = client.post(
        "/api/v1/voice/transcribe",
        content=b"%PDF-1.4 fake document content",
        headers={**p0_headers, "Content-Type": "audio/wav"},
    )
    assert r_pdf.status_code == 422

    # Oversized audio (> 5 MB) rejected (422)
    r_big = client.post(
        "/api/v1/voice/transcribe",
        content=b"RIFF" + b"\x00" * (5 * 1024 * 1024 + 64),
        headers={**p0_headers, "Content-Type": "audio/wav"},
    )
    assert r_big.status_code == 422

    # Duration > 60s rejected (422)
    long_wav = _make_wav_bytes(62.0, sample_rate=8000)
    r_long = client.post(
        "/api/v1/voice/transcribe",
        content=long_wav,
        headers={**p0_headers, "Content-Type": "audio/wav"},
    )
    assert r_long.status_code == 422

    # Unsupported language rejected (422)
    r_lang = client.post(
        "/api/v1/voice/transcribe?language=xx",
        content=wav_bytes,
        headers={**p0_headers, "Content-Type": "audio/wav"},
    )
    assert r_lang.status_code == 422


def test_voice_booking_flow_and_recovery_pending_verification(phase6_env: dict) -> None:
    client: TestClient = phase6_env["client"]
    factory: sessionmaker[Session] = phase6_env["factory"]
    mock_smallest: ScriptedMockSmallestClient = phase6_env["mock_smallest"]
    p0_headers: dict = phase6_env["p0_headers"]
    staff_headers: dict = phase6_env["staff_headers"]
    wav = _make_wav_bytes(0.4)

    # 1. Start authenticated VOICE conversation -> greeting synthesized as WAV
    c_resp = client.post(
        "/api/v1/voice/conversations",
        headers=p0_headers,
        json={"language": "en", "synthesize_greeting": True},
    )
    assert c_resp.status_code == 201
    cid = c_resp.json()["conversation_id"]
    assert c_resp.json()["audio_format"] == "wav"
    assert c_resp.json()["audio_sample_rate"] == 24000
    assert base64.b64decode(c_resp.json()["audio_base64"])[:4] == b"RIFF"

    # 2. Complete audio-to-audio booking flow
    mock_smallest.transcripts = [
        "I want to book a Cardiology appointment",
        "1",
        "1",
        "yes",
    ]
    r1 = client.post(
        f"/api/v1/voice/conversations/{cid}/turn?message_id=v-book-1",
        headers={**p0_headers, "Content-Type": "audio/wav"},
        content=wav,
    )
    assert r1.status_code == 200
    assert r1.json()["current_state"] == "DOCTOR_SELECTION"

    r2 = client.post(
        f"/api/v1/voice/conversations/{cid}/turn?message_id=v-book-2",
        headers={**p0_headers, "Content-Type": "audio/wav"},
        content=wav,
    )
    assert r2.json()["current_state"] == "SLOT_SELECTION"

    r3 = client.post(
        f"/api/v1/voice/conversations/{cid}/turn?message_id=v-book-3",
        headers={**p0_headers, "Content-Type": "audio/wav"},
        content=wav,
    )
    assert r3.json()["current_state"] == "AWAITING_CONFIRMATION"
    assert "confirmed" not in r3.json()["assistant_response"].lower() or "please confirm" in r3.json()["assistant_response"].lower()

    r4 = client.post(
        f"/api/v1/voice/conversations/{cid}/turn?message_id=v-book-4",
        headers={**p0_headers, "Content-Type": "audio/wav"},
        content=wav,
    )
    assert r4.status_code == 200
    body4 = r4.json()
    assert body4["current_state"] == "VERIFIED_COMPLETION"
    b_ref = body4["verified_action_result"]["booking_reference"]
    assert b_ref in body4["assistant_response"]
    assert base64.b64decode(body4["audio_base64"])[:4] == b"RIFF"
    assert body4["voice_telemetry"]["stt_latency_ms"] > 0
    assert body4["voice_telemetry"]["tts_latency_ms"] > 0

    # 3. Unknown transaction outcome speaks pending verification, then reconciles cleanly
    p2: Patient = phase6_env["patients"][2]
    c_rec = client.post(
        "/api/v1/voice/conversations",
        headers=staff_headers,
        json={"language": "en", "patient_id": str(p2.id), "synthesize_greeting": False},
    ).json()
    cid_rec = c_rec["conversation_id"]
    mock_smallest.transcripts = ["Book Cardiology", "2", "1", "yes", "Check status"]
    for idx, mid in enumerate(["vr-1", "vr-2", "vr-3"], 1):
        client.post(
            f"/api/v1/voice/conversations/{cid_rec}/turn?message_id={mid}",
            headers={**staff_headers, "Content-Type": "audio/wav"},
            content=wav,
        )
    r_unk = client.post(
        f"/api/v1/voice/conversations/{cid_rec}/turn?message_id=vr-fault",
        headers={
            **staff_headers,
            "Content-Type": "audio/wav",
            "X-CareLoop-Fault": "AFTER_COMMIT_BEFORE_READBACK",
        },
        content=wav,
    )
    assert r_unk.status_code == 200
    assert r_unk.json()["current_state"] == "PENDING_VERIFICATION"
    assert "pending" in r_unk.json()["assistant_response"].lower()
    assert r_unk.json()["audio_base64"] is not None

    RecoveryWorker(factory, worker_id="p6-voice-worker").run_once(
        abandoned_threshold_seconds=0
    )
    r_done = client.post(
        f"/api/v1/voice/conversations/{cid_rec}/turn?message_id=vr-check",
        headers={**staff_headers, "Content-Type": "audio/wav"},
        content=wav,
    )
    assert r_done.json()["current_state"] == "VERIFIED_COMPLETION"
    assert r_done.json()["verified_action_result"]["booking_reference"] in r_done.json()["assistant_response"]


def test_voice_urgent_escalation_tts_timeout_fallback_and_kannada(phase6_env: dict) -> None:
    client: TestClient = phase6_env["client"]
    mock_smallest: ScriptedMockSmallestClient = phase6_env["mock_smallest"]
    staff_headers: dict = phase6_env["staff_headers"]
    wav = _make_wav_bytes(0.4)

    # Urgent escalation with TTS timeout -> MUST return emergency guidance text safely
    c_emg = client.post(
        "/api/v1/voice/conversations",
        headers=staff_headers,
        json={"language": "kn", "synthesize_greeting": False},
    ).json()
    cid_kn = c_emg["conversation_id"]
    assert c_emg["language"] == "kn"

    mock_smallest.tts_mode = "timeout"
    mock_smallest.transcripts = ["ನನಗೆ ತೀವ್ರ ಎದೆ ನೋವು ಮತ್ತು ಉಸಿರಾಟದ ತೊಂದರೆ ಇದೆ"]
    try:
        r_emg = client.post(
            f"/api/v1/voice/conversations/{cid_kn}/turn?message_id=v-kn-emg",
            headers={**staff_headers, "Content-Type": "audio/wav"},
            content=wav,
        )
    finally:
        mock_smallest.tts_mode = "ok"

    assert r_emg.status_code == 200
    body = r_emg.json()
    assert body["language"] == "kn"
    assert body["current_state"] == "URGENT_ESCALATION"
    assert "112" in body["assistant_response"]
    assert body["tts_fallback_used"] is True
    assert body["audio_base64"] is None
    assert body["handoff_status"]["priority"] == "URGENT"
    assert body["handoff_status"]["acknowledged_at"] is None


def test_voice_interruption_stops_audio_and_never_duplicates_mutation(
    phase6_env: dict,
) -> None:
    client: TestClient = phase6_env["client"]
    factory: sessionmaker[Session] = phase6_env["factory"]
    mock_smallest: ScriptedMockSmallestClient = phase6_env["mock_smallest"]
    staff_headers: dict = phase6_env["staff_headers"]
    p3: Patient = phase6_env["patients"][3]
    wav = _make_wav_bytes(0.4)

    c_int = client.post(
        "/api/v1/voice/conversations",
        headers=staff_headers,
        json={"language": "en", "patient_id": str(p3.id), "synthesize_greeting": False},
    ).json()
    cid = c_int["conversation_id"]

    # Reach AWAITING_CONFIRMATION
    mock_smallest.transcripts = ["Book Cardiology", "1", "2"]
    last_setup = None
    for mid in ("vi-1", "vi-2", "vi-3"):
        last_setup = client.post(
            f"/api/v1/voice/conversations/{cid}/turn?message_id={mid}",
            headers={**staff_headers, "Content-Type": "audio/wav"},
            content=wav,
        )
        assert last_setup.status_code == 200
    assert last_setup is not None
    assert last_setup.json()["current_state"] == "AWAITING_CONFIRMATION"

    # Confirm via streaming TTS while interrupting mid-stream
    import threading

    mock_smallest.tts_mode = "slow_stream"
    stream_started = threading.Event()
    mock_smallest.stream_started_event = stream_started
    mock_smallest.transcripts = ["yes"]
    results: list[dict] = []
    errors: list[str] = []

    def _run_slow_turn() -> None:
        try:
            local_client = TestClient(phase6_env["app"])
            r = local_client.post(
                f"/api/v1/voice/conversations/{cid}/turn?message_id=vi-confirm&stream_tts=true",
                headers={**staff_headers, "Content-Type": "audio/wav"},
                content=wav,
            )
            results.append({"status": r.status_code, "body": r.json()})
        except Exception as exc:
            errors.append(f"{type(exc).__name__}: {exc}")

    t = threading.Thread(target=_run_slow_turn)
    t.start()
    assert stream_started.wait(timeout=30.0), f"Slow TTS stream did not start; results={results} errors={errors}"
    r_stop = client.post(
        f"/api/v1/voice/conversations/{cid}/interrupt?reason=patient_spoke",
        headers=staff_headers,
    )
    t.join(timeout=15.0)
    mock_smallest.tts_mode = "ok"
    mock_smallest.stream_started_event = None

    assert not errors, f"Slow turn thread errored: {errors}"
    assert r_stop.status_code == 200
    assert r_stop.json()["interrupted"] is True
    assert results and results[0]["status"] == 200
    assert results[0]["body"]["interrupted"] is True
    assert results[0]["body"]["audio_bytes_length"] == 0
    assert results[0]["body"]["audio_base64"] is None

    # Replay same message_id after interruption -> still only 1 appointment in PostgreSQL!
    mock_smallest.transcripts = ["yes"]
    r_replay = client.post(
        f"/api/v1/voice/conversations/{cid}/turn?message_id=vi-confirm",
        headers={**staff_headers, "Content-Type": "audio/wav"},
        content=wav,
    )
    assert r_replay.status_code == 200
    assert r_replay.json()["duplicate_replay"] is True

    with factory() as s:
        appts = (
            s.execute(
                select(Appointment).where(
                    Appointment.hospital_id == phase6_env["hosp_id"],
                    Appointment.patient_id == p3.id,
                    Appointment.status == "CONFIRMED",
                )
            )
            .scalars()
            .all()
        )
        assert len(appts) == 1

    # WebSocket streaming + cross-patient isolation + interrupt frame check
    with pytest.raises(Exception):
        with client.websocket_connect(
            f"/api/v1/voice/conversations/{cid}/stream?token={phase6_env['p0_tok']}"
        ):
            pass
    staff_tok = staff_headers["Authorization"].split(" ", 1)[1]
    mock_smallest.transcripts = ["Check status"]
    with client.websocket_connect(
        f"/api/v1/voice/conversations/{cid}/stream?token={staff_tok}"
    ) as ws:
        ws.send_json(
            {
                "type": "audio",
                "audio_base64": base64.b64encode(wav).decode("ascii"),
                "audio_format": "wav",
                "message_id": "vi-ws-1",
            }
        )
        events = []
        while True:
            msg = ws.receive_json()
            events.append(msg["type"])
            if msg["type"] in {"complete", "error", "interrupted"}:
                break
        assert "transcript" in events
        assert "controller_result" in events
        assert "tts_chunk" in events
        assert "complete" in events

        ws.send_json({"type": "interrupt", "reason": "user_barge_in"})
        int_msg = ws.receive_json()
        assert int_msg["type"] == "interrupted"
        assert int_msg["interrupted"] is True
