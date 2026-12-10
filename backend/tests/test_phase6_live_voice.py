"""Live Smallest.ai (Pulse STT + Lightning v3.1 Pro TTS) & GPT-5 Nano voice smoke tests.

Skipped automatically when SMALLEST_API_KEY, OPENAI_API_KEY, or PostgreSQL is unavailable.
Uses isolated temporary schema (`careloop_test_p6_live_<uuid>`) and resets readiness cache.
"""

from __future__ import annotations

import asyncio
import base64
from pathlib import Path
import uuid

from alembic import command
from alembic.config import Config as AlembicConfig
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.core.auth import create_synthetic_demo_token
from app.core.config import get_settings
from app.db.seed import HOSPITAL_CODE, seed_synthetic_hospital
from app.db.session import get_db_session_factory, normalize_database_url
from app.main import create_app
from app.models import Appointment, Hospital, Patient, StaffProfile
from app.voice.smallest_client import (
    SmallestVoiceClient,
    set_cached_smallest_verification,
)

_BACKEND_DIR = Path(__file__).resolve().parents[1]


@pytest.mark.live_voice
def test_live_smallest_capabilities_and_multilingual_roundtrip() -> None:
    settings = get_settings()
    if not settings.is_smallest_configured:
        pytest.skip("SMALLEST_API_KEY is not configured.")

    client = SmallestVoiceClient(settings)
    try:
        cap = asyncio.run(client.verify_capabilities())
        if not cap.verified and "Connect" in cap.note:
            pytest.skip("Smallest.ai unreachable from current sandbox/network environment.")
        assert cap.verified is True
        assert cap.voice_found is True
        assert cap.voice_id == "meher"
        assert set(cap.supported_careloop_languages) == {"en", "kn", "hi"}

        phrases = {
            "en": "Hello, I would like to book a Cardiology appointment.",
            "kn": "ನಮಸ್ಕಾರ, ನನಗೆ ಕಾರ್ಡಿಯಾಲಜಿ ಅಪಾಯಿಂಟ್ಮೆಂಟ್ ಬೇಕು.",
            "hi": "नमस्ते, मुझे कार्डियोलॉजी अपॉइंटमेंट बुक करना है।",
        }
        for lang, phrase in phrases.items():
            tts = asyncio.run(client.synthesize_speech(phrase, language=lang))
            assert tts.provider_status == "ok", f"TTS failed for {lang}: {tts.error_code}"
            assert tts.audio_bytes[:4] == b"RIFF"
            assert tts.sample_rate == 24000

            stt = asyncio.run(
                client.transcribe_audio(tts.audio_bytes, language=lang, content_type="audio/wav")
            )
            assert stt.provider_status == "ok", f"STT failed for {lang}: {stt.error_code}"
            assert len(stt.transcript) > 5
    finally:
        set_cached_smallest_verification(None)


@pytest.mark.live_voice
def test_live_end_to_end_audio_to_audio_booking_turn() -> None:
    settings = get_settings()
    if (
        not settings.is_database_configured
        or not settings.is_smallest_configured
        or not settings.is_openai_configured
        or settings.database_url is None
    ):
        pytest.skip("Database, OpenAI, or Smallest.ai credentials are not configured.")

    db_url = normalize_database_url(settings.database_url.get_secret_value())
    schema_name = f"careloop_test_p6_live_{uuid.uuid4().hex[:10]}"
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

    cfg = AlembicConfig(str(_BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(_BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    cfg.cmd_opts = type("CmdOpts", (), {"x": [f"schema={schema_name}"]})()
    engine = None
    try:
        command.upgrade(cfg, "head")
        engine = create_engine(
            db_url, pool_size=4, max_overflow=2, pool_pre_ping=True, connect_args={"connect_timeout": 10}
        )

        @event.listens_for(engine, "connect")
        def _set_search_path(dbapi_conn, _conn_record) -> None:
            cursor = dbapi_conn.cursor()
            cursor.execute(f'SET search_path TO "{schema_name}", extensions, public')
            cursor.close()
            dbapi_conn.commit()

        factory = sessionmaker(
            bind=engine, class_=Session, autoflush=False, autocommit=False, expire_on_commit=False
        )
        with factory() as s:
            seed_synthetic_hospital(s)
            hosp = s.execute(select(Hospital).where(Hospital.code == HOSPITAL_CODE)).scalar_one()
            patient = s.execute(
                select(Patient).where(Patient.hospital_id == hosp.id, Patient.mrn == "MRN-SYN-1001")
            ).scalar_one()

        tok = create_synthetic_demo_token(
            settings, hospital_id=hosp.id, actor_type="PATIENT", actor_id=patient.id
        )
        headers = {"Authorization": f"Bearer {tok}"}

        app = create_app()
        app.dependency_overrides[get_db_session_factory] = lambda: factory
        client = TestClient(app)
        voice_client = SmallestVoiceClient(settings)

        # Start voice conversation
        c_start = client.post(
            "/api/v1/voice/conversations",
            headers=headers,
            json={"language": "en", "synthesize_greeting": True},
        )
        assert c_start.status_code == 201
        cid = c_start.json()["conversation_id"]

        # Synthesize synthetic patient spoken turns and feed audio-to-audio pipeline
        patient_lines = [
            "I want to book a Cardiology appointment.",
            "Option 1",
            "Option 1",
            "Yes, please confirm the booking.",
        ]
        last_body = None
        for idx, line in enumerate(patient_lines, 1):
            tts_in = asyncio.run(voice_client.synthesize_speech(line, language="en"))
            assert tts_in.provider_status == "ok"
            resp = client.post(
                f"/api/v1/voice/conversations/{cid}/turn?message_id=live-turn-{idx}",
                headers={**headers, "Content-Type": "audio/wav"},
                content=tts_in.audio_bytes,
            )
            assert resp.status_code == 200
            last_body = resp.json()
            assert last_body["voice_telemetry"]["stt_provider_status"] == "ok"
            assert last_body["voice_telemetry"]["tts_provider_status"] == "ok"
            assert base64.b64decode(last_body["audio_base64"])[:4] == b"RIFF"

        assert last_body is not None
        assert last_body["current_state"] == "VERIFIED_COMPLETION"
        booking_ref = last_body["verified_action_result"]["booking_reference"]
        assert booking_ref in last_body["assistant_response"]

        with factory() as s:
            appt = s.execute(
                select(Appointment).where(Appointment.booking_reference == booking_ref)
            ).scalar_one()
            assert appt.status == "CONFIRMED"
    finally:
        set_cached_smallest_verification(None)
        if engine is not None:
            engine.dispose()
        with admin_engine.connect() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE'))
            conn.commit()
        admin_engine.dispose()
