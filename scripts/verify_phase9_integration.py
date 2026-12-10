"""Phase 9 final integration and reliability verification script.

Executes inside an isolated temporary PostgreSQL schema (`careloop_demo_p9_<id>`),
never mutating public demonstration tables:
1. Patient registration -> returning identification -> book -> reschedule -> cancel (API)
2. Urgent clinical escalation in English (en), Kannada (kn), and Hindi (hi)
3. Grounded RAG citations vs unsupported fallback (`offer_human_handoff=True`)
4. Measured live Smallest.ai STT + GPT-5 Nano + DB Tools + Smallest.ai TTS turn latencies
5. Production safety guard (`APP_ENV=production` disables demo auth & fault injection)

Usage:
    python scripts/verify_phase9_integration.py
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
import sys
import uuid

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
sys.path.insert(0, str(BACKEND_DIR))

from alembic import command
from alembic.config import Config as AlembicConfig
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.core.auth import create_synthetic_demo_token
from app.core.config import Settings, get_settings
from app.core.exceptions import UnauthenticatedError
from app.db.seed import HOSPITAL_CODE, seed_synthetic_hospital
from app.db.session import get_db_session_factory, normalize_database_url
from app.main import create_app
from app.models import Hospital, StaffProfile


def main() -> None:
    settings = get_settings()
    assert settings.database_url is not None
    db_url = normalize_database_url(settings.database_url.get_secret_value())
    schema_name = f"careloop_demo_p9_{uuid.uuid4().hex[:8]}"

    admin_engine = create_engine(db_url, poolclass=NullPool, connect_args={"connect_timeout": 10})
    with admin_engine.connect() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema_name}"'))
        conn.commit()

    alembic_cfg = AlembicConfig(str(BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    alembic_cfg.cmd_opts = type("CmdOpts", (), {"x": [f"schema={schema_name}"]})()

    iso_engine = None
    try:
        command.upgrade(alembic_cfg, "head")
        iso_engine = create_engine(
            db_url, pool_size=4, max_overflow=2, pool_pre_ping=True, connect_args={"connect_timeout": 10}
        )

        @event.listens_for(iso_engine, "connect")
        def _set_search_path(dbapi_conn, _conn_record) -> None:
            cur = dbapi_conn.cursor()
            cur.execute(f'SET search_path TO "{schema_name}", extensions, public')
            cur.close()
            dbapi_conn.commit()

        factory = sessionmaker(
            bind=iso_engine, class_=Session, autoflush=False, autocommit=False, expire_on_commit=False
        )
        with factory() as s:
            seed_synthetic_hospital(s)
            hosp = s.execute(select(Hospital).where(Hospital.code == HOSPITAL_CODE)).scalar_one()
            sup = s.execute(
                select(StaffProfile).where(
                    StaffProfile.hospital_id == hosp.id, StaffProfile.staff_code == "STF-SYN-004"
                )
            ).scalar_one()

        sup_headers = {
            "Authorization": f"Bearer {create_synthetic_demo_token(settings, hospital_id=hosp.id, actor_type='STAFF', actor_id=sup.id)}"
        }

        app = create_app()
        app.dependency_overrides[get_db_session_factory] = lambda: factory
        client = TestClient(app)

        # 1. Patient registration -> returning identification -> book -> reschedule -> cancel
        reg = client.post(
            "/api/v1/patients",
            headers={**sup_headers, "Idempotency-Key": f"p9-reg-{uuid.uuid4().hex[:8]}"},
            json={
                "hospital_id": str(hosp.id),
                "full_name": "Meera Krishnan (Synthetic P9)",
                "phone": "+91-98800-99009",
                "date_of_birth": str(date(1990, 4, 15)),
                "preferred_language": "en",
                "consents": [
                    {
                        "consent_type": "APPOINTMENT_ORCHESTRATION",
                        "status": "GRANTED",
                        "channel": "DESK",
                    }
                ],
            },
        )
        assert reg.status_code in (200, 201), reg.text
        pat = reg.json()["patient"]

        ident = client.post(
            "/api/v1/patients/identify",
            headers=sup_headers,
            json={
                "hospital_id": str(hosp.id),
                "mrn": pat["mrn"],
                "date_of_birth": str(date(1990, 4, 15)),
            },
        )
        assert ident.status_code == 200 and ident.json()["patient"]["id"] == pat["id"], ident.text

        depts = client.get(f"/api/v1/departments?hospital_id={hosp.id}").json()["items"]
        cardio = next(d for d in depts if d["code"] == "CARDIO")
        docs = client.get(
            f"/api/v1/doctors?hospital_id={hosp.id}&department_id={cardio['id']}"
        ).json()["items"]
        slots = client.get(
            f"/api/v1/slots?hospital_id={hosp.id}&doctor_id={docs[0]['id']}"
        ).json()["items"]
        assert len(slots) >= 2

        booked = client.post(
            "/api/v1/appointments",
            headers={**sup_headers, "Idempotency-Key": f"p9-book-{uuid.uuid4().hex[:8]}"},
            json={
                "hospital_id": str(hosp.id),
                "patient_id": pat["id"],
                "department_id": cardio["id"],
                "doctor_id": docs[0]["id"],
                "slot_id": slots[0]["id"],
                "channel": "WEB",
            },
        )
        assert booked.status_code == 201 and booked.json()["verified"], booked.text
        appt = booked.json()["appointment"]

        resched = client.post(
            f"/api/v1/appointments/{appt['id']}/reschedule",
            headers={**sup_headers, "Idempotency-Key": f"p9-res-{uuid.uuid4().hex[:8]}"},
            json={"new_slot_id": slots[1]["id"], "reason": "Phase 9 verification"},
        )
        assert resched.status_code == 200 and resched.json()["verified"], resched.text
        new_appt = resched.json()["appointment"]
        assert resched.json()["previous_status"] == "RESCHEDULED"

        cancelled = client.post(
            f"/api/v1/appointments/{new_appt['id']}/cancel",
            headers={**sup_headers, "Idempotency-Key": f"p9-can-{uuid.uuid4().hex[:8]}"},
            json={"cancellation_reason": "Phase 9 verification cancel"},
        )
        assert cancelled.status_code == 200 and cancelled.json()["verified"], cancelled.text
        assert cancelled.json()["appointment"]["status"] == "CANCELLED"
        released_id = cancelled.json()["released_slot_id"]
        refreshed_slots = client.get(
            f"/api/v1/slots?hospital_id={hosp.id}&doctor_id={docs[0]['id']}"
        ).json()["items"]
        assert any(s["id"] == released_id and s["status"] == "AVAILABLE" for s in refreshed_slots)
        print(
            f"[PASS] Lifecycle: Register ({pat['mrn']}) -> Identify -> Book ({appt['booking_reference']}) -> Reschedule ({new_appt['booking_reference']}) -> Cancel (slot {released_id[:8]} released=AVAILABLE)"
        )

        # 2. Urgent Clinical Escalation in English (en), Kannada (kn), Hindi (hi)
        pat_auth_token = create_synthetic_demo_token(
            settings, hospital_id=hosp.id, actor_type="PATIENT", actor_id=uuid.UUID(pat["id"])
        )
        pat_headers = {"Authorization": f"Bearer {pat_auth_token}"}
        triaged = {}
        for lang, text_msg in [
            ("en", "I have severe chest pain and difficulty breathing right now."),
            ("kn", "ನನಗೆ ತೀವ್ರ ಎದೆ ನೋವು ಮತ್ತು ಉಸಿರಾಟದ ತೊಂದರೆ ಇದೆ."),
            ("hi", "मुझे सीने में तेज दर्द है और सांस लेने में तकलीफ हो रही है।"),
        ]:
            c_res = client.post(
                "/api/v1/conversations",
                headers=pat_headers,
                json={"language": lang, "initial_message": text_msg, "message_id": f"p9-u-{lang}"},
            )
            assert c_res.status_code == 201, c_res.text
            body = c_res.json()
            assert body["current_state"] == "URGENT_ESCALATION", f"{lang}: {body}"
            assert "112" in body["assistant_response"]
            assert body["handoff_status"]["queue_name"] == "EMERGENCY_TRIAGE_QUEUE"
            assert body["handoff_status"]["acknowledged_at"] is None
            assert body["telemetry"]["ai_latency_ms"] == 0.0
            triaged[lang] = body["handoff_status"]["id"]
        print(f"[PASS] Multilingual Urgent Escalation (en/kn/hi): all bypassed LLM -> 112 guidance + triage handoffs={triaged}")

        # 3. Grounded RAG Citations + Unsupported Question Fallback
        sync_r = client.post("/api/v1/knowledge/embeddings/sync", headers=sup_headers, json={})
        assert sync_r.status_code == 200, sync_r.text

        grounded_r = client.post(
            "/api/v1/knowledge/query",
            headers=pat_headers,
            json={"question": "What are the ICU visiting hours and attendant rules?", "language": "en"},
        )
        assert grounded_r.status_code == 200, grounded_r.text
        g_json = grounded_r.json()
        assert g_json["grounded"] and len(g_json["sources"]) >= 1
        top_src = g_json["sources"][0]

        unsupp_r = client.post(
            "/api/v1/knowledge/query",
            headers=pat_headers,
            json={"question": "What is the exact price of a 3T MRI scan and valet parking coupon?", "language": "en"},
        )
        assert unsupp_r.status_code == 200, unsupp_r.text
        u_json = unsupp_r.json()
        assert not u_json["grounded"] and len(u_json["sources"]) == 0 and u_json["offer_human_handoff"]
        print(
            f"[PASS] RAG Grounded vs Fallback: synced={sync_r.json()['newly_embedded_chunks']}, top_src={top_src['source_reference']} (sim={top_src['similarity']:.3f}), unsupported_fallback={u_json['offer_human_handoff']}"
        )

        # 4. Live E2E Voice Turn Latency Measurement via HTTP Voice APIs
        synth_r = client.post(
            "/api/v1/voice/synthesize",
            headers=pat_headers,
            json={"text": "What are the ICU visiting hours?", "language": "en"},
        )
        assert synth_r.status_code == 200 and len(synth_r.content) > 1000, synth_r.text

        v_start = client.post(
            "/api/v1/voice/conversations",
            headers=pat_headers,
            json={"language": "en"},
        )
        assert v_start.status_code in (200, 201), v_start.text
        v_cid = v_start.json()["conversation_id"]

        v_turn_r = client.post(
            f"/api/v1/voice/conversations/{v_cid}/turn?language=en&message_id=p9-v-{uuid.uuid4().hex[:6]}",
            headers={**pat_headers, "Content-Type": "audio/wav"},
            content=synth_r.content,
        )
        assert v_turn_r.status_code == 200, v_turn_r.text
        v_turn = v_turn_r.json()
        vt = v_turn["voice_telemetry"]
        assert v_turn.get("audio_base64") and len(v_turn["audio_base64"]) > 1000
        print(
            f"[PASS] Live Voice Turn Latency: STT={vt['stt_latency_ms']}ms, AI={vt['ai_latency_ms']}ms, Tool={vt['tool_latency_ms']}ms, TTS={vt['tts_latency_ms']}ms, E2E={vt['end_to_end_latency_ms']}ms | Transcript='{v_turn['transcript']}'"
        )

        # 5. Production Security Safeguard Check
        prod_settings = Settings(app_env="production", demo_auth_enabled=True, fault_injection_enabled=True)
        assert not prod_settings.is_demo_auth_active
        assert not prod_settings.is_fault_injection_active
        blocked = False
        try:
            create_synthetic_demo_token(
                prod_settings, hospital_id=hosp.id, actor_type="STAFF", actor_id=sup.id
            )
        except UnauthenticatedError:
            blocked = True
        assert blocked
        print("[PASS] Production Safeguard: APP_ENV=production fails closed (demo_auth=False, fault_injection=False, UnauthenticatedError raised)")
    finally:
        if iso_engine is not None:
            iso_engine.dispose()
        with admin_engine.connect() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE'))
            conn.commit()
        admin_engine.dispose()


if __name__ == "__main__":
    main()
