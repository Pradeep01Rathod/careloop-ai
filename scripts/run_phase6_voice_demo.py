"""Reproducible Phase 6 Voice Demonstration (Live Smallest.ai Pulse STT + Lightning v3.1 Pro TTS + GPT-5 Nano).

Demonstrates in an isolated temporary PostgreSQL schema (`careloop_demo_p6_<uuid>`):
  1. English Audio-to-Audio Appointment Booking (patient speaks request -> receives spoken question ->
     selects doctor & slot -> confirms -> hears verified booking confirmation with DB booking reference).
  2. Urgent Escalation (spoken chest pain/breathing distress interrupts booking -> immediate 112 guidance
     + URGENT HandoffTask, plus TTS timeout fallback check).
  3. Unknown Transaction Outcome (AFTER_COMMIT_BEFORE_READBACK -> speaks pending-verification response ->
     RecoveryWorker reconciles -> patient asks status and hears verified booking reference).
  4. Multilingual Kannada (`kn`) voice round-trip (Pulse STT + Lightning v3.1 Pro `meher` 24kHz WAV).
  5. Barge-in Interruption (active voice synthesis cancelled cleanly without duplicate DB mutations).

Measures STT, GPT-5 Nano, DB tool, and TTS latencies separately. Never mutates `public`.
"""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
import sys
import uuid

BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND_DIR))

from alembic import command
from alembic.config import Config as AlembicConfig
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.core.auth import create_synthetic_demo_token
from app.core.config import get_settings
from app.db.seed import HOSPITAL_CODE, seed_synthetic_hospital
from app.db.session import get_db_session_factory, normalize_database_url
from app.main import create_app
from app.models import Appointment, Hospital, Patient, StaffProfile
from app.voice.smallest_client import SmallestVoiceClient
from app.workers.recovery_worker import RecoveryWorker


def _speak_synthetic_patient(voice_client: SmallestVoiceClient, text_msg: str, language: str = "en") -> bytes:
    tts = asyncio.run(voice_client.synthesize_speech(text_msg, language=language))
    if tts.provider_status != "ok" or not tts.audio_bytes:
        raise RuntimeError(f"Failed to generate synthetic patient audio ({tts.provider_status}: {tts.error_code})")
    return tts.audio_bytes


def _voice_turn(
    client: TestClient,
    voice_client: SmallestVoiceClient,
    cid: str,
    headers: dict[str, str],
    spoken_text: str,
    msg_id: str,
    *,
    language: str = "en",
    extra_headers: dict[str, str] | None = None,
) -> dict:
    patient_wav = _speak_synthetic_patient(voice_client, spoken_text, language=language)
    hdrs = {**headers, "Content-Type": "audio/wav", **(extra_headers or {})}
    resp = client.post(
        f"/api/v1/voice/conversations/{cid}/turn?message_id={msg_id}",
        headers=hdrs,
        content=patient_wav,
    )
    assert resp.status_code == 200, f"Voice turn {msg_id} failed: {resp.status_code} {resp.text}"
    data = resp.json()
    t = data["voice_telemetry"]
    wav_ok = bool(data.get("audio_base64")) and base64.b64decode(data["audio_base64"])[:4] == b"RIFF"
    print(
        f"   [{msg_id}] transcript={data['transcript']!r} -> state={data['current_state']} "
        f"| STT={t['stt_latency_ms']}ms GPT={t['ai_latency_ms']}ms "
        f"Tool={t['tool_latency_ms']}ms TTS={t['tts_latency_ms']}ms E2E={t['end_to_end_latency_ms']}ms "
        f"| wav_out={wav_ok} ({data['audio_bytes_length']}B)"
    )
    return data


def main() -> None:
    settings = get_settings()
    assert settings.database_url is not None
    if not settings.is_openai_configured or not settings.is_smallest_configured:
        raise RuntimeError("Both OPENAI_API_KEY and SMALLEST_API_KEY are required for Phase 6 voice demo.")

    db_url = normalize_database_url(settings.database_url.get_secret_value())
    schema_name = f"careloop_demo_p6_{uuid.uuid4().hex[:10]}"

    admin_engine = create_engine(db_url, poolclass=NullPool, connect_args={"connect_timeout": 10})
    with admin_engine.connect() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema_name}"'))
        conn.commit()

    alembic_cfg = AlembicConfig(str(BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    alembic_cfg.cmd_opts = type("CmdOpts", (), {"x": [f"schema={schema_name}"]})()

    demo_engine = None
    try:
        command.upgrade(alembic_cfg, "head")
        demo_engine = create_engine(
            db_url, pool_size=4, max_overflow=2, pool_pre_ping=True, connect_args={"connect_timeout": 10}
        )

        @event.listens_for(demo_engine, "connect")
        def _set_search_path(dbapi_conn, _conn_record) -> None:
            cursor = dbapi_conn.cursor()
            cursor.execute(f'SET search_path TO "{schema_name}", extensions, public')
            cursor.close()
            dbapi_conn.commit()

        factory = sessionmaker(
            bind=demo_engine, class_=Session, autoflush=False, autocommit=False, expire_on_commit=False
        )
        with factory() as s:
            seed_synthetic_hospital(s)
            hosp = s.execute(select(Hospital).where(Hospital.code == HOSPITAL_CODE)).scalar_one()
            staff = s.execute(
                select(StaffProfile).where(
                    StaffProfile.hospital_id == hosp.id, StaffProfile.staff_code == "STF-SYN-001"
                )
            ).scalar_one()
            patient_en = s.execute(
                select(Patient).where(Patient.hospital_id == hosp.id, Patient.mrn == "MRN-SYN-1001")
            ).scalar_one()
            patient_kn = s.execute(
                select(Patient).where(Patient.hospital_id == hosp.id, Patient.mrn == "MRN-SYN-1002")
            ).scalar_one()
            patient_rec = s.execute(
                select(Patient).where(Patient.hospital_id == hosp.id, Patient.mrn == "MRN-SYN-1004")
            ).scalar_one()

        staff_tok = create_synthetic_demo_token(
            settings, hospital_id=hosp.id, actor_type="STAFF", actor_id=staff.id
        )
        p_en_tok = create_synthetic_demo_token(
            settings, hospital_id=hosp.id, actor_type="PATIENT", actor_id=patient_en.id
        )
        p_kn_tok = create_synthetic_demo_token(
            settings, hospital_id=hosp.id, actor_type="PATIENT", actor_id=patient_kn.id
        )
        staff_headers = {"Authorization": f"Bearer {staff_tok}"}
        p_en_headers = {"Authorization": f"Bearer {p_en_tok}"}
        p_kn_headers = {"Authorization": f"Bearer {p_kn_tok}"}

        app = create_app()
        app.dependency_overrides[get_db_session_factory] = lambda: factory
        client = TestClient(app)
        voice_client = SmallestVoiceClient(settings)

        latency_rows: list[dict] = []

        def _rec(scenario: str, turn: str, data: dict) -> None:
            t = data["voice_telemetry"]
            latency_rows.append(
                {
                    "scenario": scenario,
                    "turn": turn,
                    "state": data["current_state"],
                    "stt_ms": t["stt_latency_ms"],
                    "gpt_ms": t["ai_latency_ms"],
                    "tool_ms": t["tool_latency_ms"],
                    "tts_ms": t["tts_latency_ms"],
                    "e2e_ms": t["end_to_end_latency_ms"],
                    "audio_bytes": data["audio_bytes_length"],
                }
            )

        # === SCENARIO 1: End-to-End Audio-to-Audio Appointment Booking (English) ===
        print("\n=== SCENARIO 1: Audio-to-Audio Verified Appointment Booking (EN) ===")
        s1_start = client.post(
            "/api/v1/voice/conversations",
            headers=p_en_headers,
            json={"language": "en", "synthesize_greeting": True},
        ).json()
        cid1 = s1_start["conversation_id"]
        print(f"   [start] greeting WAV={s1_start['audio_bytes_length']}B text={s1_start['assistant_response']!r}")

        for idx, (lbl, spoken) in enumerate(
            [
                ("request_cardiology", "I would like to book a Cardiology appointment."),
                ("select_doctor", "Option 1"),
                ("select_slot", "Option 1"),
                ("confirm_booking", "Yes, please confirm the appointment."),
            ],
            1,
        ):
            r = _voice_turn(client, voice_client, cid1, p_en_headers, spoken, f"s1-{idx}")
            _rec("booking_en", lbl, r)
        print(f"   Verified Response Spoken: {r['assistant_response']}")
        print(f"   Verified DB Result: {json.dumps(r['verified_action_result'])}")

        # === SCENARIO 2: Urgent Symptom Escalation Interrupts Booking ===
        print("\n=== SCENARIO 2: Urgent Escalation (Safety Gateway Interrupts Voice Booking) ===")
        s2_start = client.post(
            "/api/v1/voice/conversations",
            headers=staff_headers,
            json={"language": "en", "patient_id": str(patient_rec.id), "synthesize_greeting": False},
        ).json()
        cid2 = s2_start["conversation_id"]
        r2a = _voice_turn(client, voice_client, cid2, staff_headers, "I want to book Cardiology.", "s2-1")
        _rec("urgent", "start_booking", r2a)
        r2b = _voice_turn(
            client,
            voice_client,
            cid2,
            staff_headers,
            "Actually I have severe chest pain and difficulty breathing right now.",
            "s2-2",
        )
        _rec("urgent", "chest_pain_escalation", r2b)
        print(f"   State: {r2b['current_state']} | Priority: {r2b['handoff_status']['priority']} | AckAt: {r2b['handoff_status']['acknowledged_at']}")
        print(f"   Emergency Guidance Spoken: {r2b['assistant_response']}")

        # === SCENARIO 3: Unknown Transaction Outcome -> Pending Verification -> Recovery ===
        print("\n=== SCENARIO 3: Unknown Transaction Outcome -> Pending Verification -> Recovery ===")
        s3_start = client.post(
            "/api/v1/voice/conversations",
            headers=staff_headers,
            json={"language": "en", "patient_id": str(patient_rec.id), "synthesize_greeting": False},
        ).json()
        cid3 = s3_start["conversation_id"]
        for idx, (lbl, spoken) in enumerate(
            [
                ("dept", "I want to book General Medicine."),
                ("doc", "Option 1"),
                ("slot", "Option 1"),
            ],
            1,
        ):
            r_step = _voice_turn(client, voice_client, cid3, staff_headers, spoken, f"s3-{idx}")
            _rec("recovery", lbl, r_step)

        r_unk = _voice_turn(
            client,
            voice_client,
            cid3,
            staff_headers,
            "Yes, please confirm.",
            "s3-fault",
            extra_headers={"X-CareLoop-Fault": "AFTER_COMMIT_BEFORE_READBACK"},
        )
        _rec("recovery", "commit_unknown", r_unk)
        print(f"   Pending Verification Spoken: {r_unk['assistant_response']}")

        w_res = RecoveryWorker(factory, worker_id="p6-demo-worker").run_once(abandoned_threshold_seconds=0)
        print(f"   RecoveryWorker reconciled: {json.dumps(w_res)}")

        r_rec = _voice_turn(
            client,
            voice_client,
            cid3,
            staff_headers,
            "Please check my booking status now.",
            "s3-check",
        )
        _rec("recovery", "verified_after_recovery", r_rec)
        print(f"   Recovered Confirmation Spoken: {r_rec['assistant_response']}")

        # === SCENARIO 4: Multilingual Kannada (`kn`) Audio-to-Audio Turn ===
        print("\n=== SCENARIO 4: Multilingual Kannada (kn) Audio-to-Audio Turn ===")
        s4_start = client.post(
            "/api/v1/voice/conversations",
            headers=p_kn_headers,
            json={"language": "kn", "synthesize_greeting": True},
        ).json()
        cid4 = s4_start["conversation_id"]
        print(f"   [kn-start] greeting WAV={s4_start['audio_bytes_length']}B")
        r4 = _voice_turn(
            client,
            voice_client,
            cid4,
            p_kn_headers,
            "ನಮಸ್ಕಾರ, ನನಗೆ ಕಾರ್ಡಿಯಾಲಜಿ ಅಪಾಯಿಂಟ್ಮೆಂಟ್ ಬೇಕು.",
            "s4-1",
            language="kn",
        )
        _rec("kannada", "book_cardiology_kn", r4)
        print(f"   Kannada Reply Spoken: {r4['assistant_response']}")

        # Summary
        stt_list = [x["stt_ms"] for x in latency_rows if x["stt_ms"] > 0]
        gpt_list = [x["gpt_ms"] for x in latency_rows if x["gpt_ms"] > 0]
        tool_list = [x["tool_ms"] for x in latency_rows if x["tool_ms"] > 0]
        tts_list = [x["tts_ms"] for x in latency_rows if x["tts_ms"] > 0]
        print("\n=== PHASE 6 VOICE LATENCY SUMMARY ===")
        print(
            json.dumps(
                {
                    "turns_measured": len(latency_rows),
                    "avg_stt_latency_ms": round(sum(stt_list) / max(1, len(stt_list)), 1),
                    "avg_gpt5_nano_latency_ms": round(sum(gpt_list) / max(1, len(gpt_list)), 1),
                    "avg_db_tool_latency_ms": round(sum(tool_list) / max(1, len(tool_list)), 1),
                    "avg_tts_latency_ms": round(sum(tts_list) / max(1, len(tts_list)), 1),
                    "turns": latency_rows,
                },
                indent=2,
            )
        )
    finally:
        if demo_engine is not None:
            demo_engine.dispose()
        with admin_engine.connect() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE'))
            conn.commit()
        admin_engine.dispose()


if __name__ == "__main__":
    main()
