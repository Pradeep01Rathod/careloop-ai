"""Reproducible Phase 5 end-to-end demonstrations (Live GPT-5 Nano + Isolated Schema).

Demonstrates:
  Journey A: New patient (Greeting -> Registration -> Dept -> Doctor -> Slot -> Confirm -> Booked)
  Journey B: Returning patient (Identify -> Retrieve -> Reschedule -> Confirm -> Updated)
  Journey C: Potential emergency (Safety Gateway interrupts booking -> 112 guidance + Urgent Handoff)
  Journey D: Reliability recovery (Commit -> AFTER_COMMIT_BEFORE_READBACK -> PENDING_VERIFICATION -> RecoveryWorker -> Grounded Ref)

Measures real GPT-5 Nano latency, token consumption, tool latency, and e2e latency.
Never modifies public database tables.
"""

from __future__ import annotations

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
from app.workers.recovery_worker import RecoveryWorker


def _step(client: TestClient, cid: str, headers: dict, message: str, msg_id: str, extra_headers: dict | None = None) -> dict:
    hdrs = {**headers, **(extra_headers or {})}
    r = client.post(
        f"/api/v1/conversations/{cid}/messages",
        headers=hdrs,
        json={"message": message, "message_id": msg_id},
    )
    assert r.status_code == 200, f"Step {msg_id} failed: {r.status_code} {r.text}"
    data = r.json()
    t = data["telemetry"]
    print(
        f"   [{msg_id}] state={data['current_state']} intent={data.get('active_intent')} "
        f"ai={t['ai_provider_status']} ({t['ai_latency_ms']}ms, {t['total_tokens']}tok)"
    )
    return data


def main() -> None:
    settings = get_settings()
    assert settings.database_url is not None
    if not settings.is_openai_configured:
        raise RuntimeError("OPENAI_API_KEY is required for live GPT-5 Nano journey demonstration.")

    db_url = normalize_database_url(settings.database_url.get_secret_value())
    schema_name = f"careloop_demo_p5_{uuid.uuid4().hex[:10]}"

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

        app = create_app()
        app.dependency_overrides[get_db_session_factory] = lambda: factory
        client = TestClient(app)

        with factory() as s:
            hosp = s.execute(select(Hospital).where(Hospital.code == HOSPITAL_CODE)).scalar_one()
            staff = s.execute(
                select(StaffProfile).where(
                    StaffProfile.hospital_id == hosp.id, StaffProfile.staff_code == "STF-SYN-001"
                )
            ).scalar_one()
            returning_patient = s.execute(
                select(Patient).where(
                    Patient.hospital_id == hosp.id, Patient.mrn == "MRN-SYN-1003"
                )
            ).scalar_one()

        staff_tok = create_synthetic_demo_token(
            settings, hospital_id=hosp.id, actor_type="STAFF", actor_id=staff.id
        )
        staff_headers = {"Authorization": f"Bearer {staff_tok}"}

        telemetry_log: list[dict] = []

        def _rec(journey_label: str, turn_label: str, resp: dict) -> None:
            t = resp["telemetry"]
            telemetry_log.append(
                {
                    "journey": journey_label,
                    "turn": turn_label,
                    "state": resp["current_state"],
                    "model_used": t["model_used"],
                    "ai_status": t["ai_provider_status"],
                    "ai_latency_ms": t["ai_latency_ms"],
                    "tool_latency_ms": t["tool_latency_ms"],
                    "e2e_latency_ms": t["end_to_end_latency_ms"],
                    "prompt_tokens": t["prompt_tokens"],
                    "completion_tokens": t["completion_tokens"],
                    "total_tokens": t["total_tokens"],
                }
            )

        # === JOURNEY A: New Patient (LIVE GPT-5 Nano) ===
        print("\n=== JOURNEY A: New Patient (Live GPT-5 Nano) ===")
        cA = client.post(
            "/api/v1/conversations",
            headers=staff_headers,
            json={"initial_message": "Hello, I need help", "message_id": "ja-0"},
        ).json()
        cidA = cA["conversation_id"]
        _rec("A", "greeting", cA)

        rand_phone = f"+9193{str(uuid.uuid4().int)[:8]}"
        turns_A = [
            ("register_intent", "I am a new patient and want to register"),
            ("full_name", "Ishaan Nair (Synthetic)"),
            ("phone", rand_phone),
            ("dob", "1994-09-12"),
            ("consent", "Yes, I grant consent"),
            ("department", "Cardiology"),
            ("doctor", "1"),
            ("slot", "1"),
            ("confirm", "Yes, please confirm the booking"),
        ]
        lastA = cA
        for idx, (label, text_msg) in enumerate(turns_A, 1):
            lastA = _step(client, cidA, staff_headers, text_msg, f"ja-{idx}")
            _rec("A", label, lastA)
        print(f"   Final State: {lastA['current_state']}")
        print(f"   Verified Booking: {json.dumps(lastA['verified_action_result'])}")

        # === JOURNEY B: Returning Patient Rescheduling (LIVE GPT-5 Nano) ===
        print("\n=== JOURNEY B: Returning Patient Rescheduling (Live GPT-5 Nano) ===")
        # First ensure returning_patient has a confirmed booking to reschedule
        cB = client.post(
            "/api/v1/conversations",
            headers=staff_headers,
            json={"initial_message": "I am a returning patient and want to book Cardiology", "message_id": "jb-0"},
        ).json()
        cidB = cB["conversation_id"]
        _rec("B", "start", cB)
        for idx, (lbl, txt) in enumerate(
            [
                ("mrn", returning_patient.mrn),
                ("dob", returning_patient.date_of_birth.isoformat()),
                ("doc", "1"),
                ("slot1", "1"),
                ("confirm_book", "Yes, confirm"),
            ],
            1,
        ):
            r = _step(client, cidB, staff_headers, txt, f"jb-b-{idx}")
            _rec("B", lbl, r)
        initial_ref = r["verified_action_result"]["booking_reference"]

        # New conversation for returning patient reschedule
        cB2 = client.post(
            "/api/v1/conversations",
            headers=staff_headers,
            json={"initial_message": "Hi, I need to reschedule my appointment", "message_id": "jb2-0"},
        ).json()
        cidB2 = cB2["conversation_id"]
        _rec("B_resched", "start", cB2)
        lastB = cB2
        for idx, (lbl, txt) in enumerate(
            [
                ("mrn", returning_patient.mrn),
                ("dob", returning_patient.date_of_birth.isoformat()),
                ("new_slot", "2"),
                ("confirm_resched", "Yes, confirm rescheduling"),
            ],
            1,
        ):
            lastB = _step(client, cidB2, staff_headers, txt, f"jb2-{idx}")
            _rec("B_resched", lbl, lastB)
        print(f"   Initial Ref={initial_ref} -> Rescheduled State={lastB['current_state']} Result={json.dumps(lastB['verified_action_result'])}")

        # === JOURNEY C: Potential Emergency (Safety Gateway Interrupts Booking) ===
        print("\n=== JOURNEY C: Potential Emergency (Safety Gateway + Urgent Handoff) ===")
        cC = client.post(
            "/api/v1/conversations",
            headers=staff_headers,
            json={"initial_message": "I want to book an appointment in Cardiology", "message_id": "jc-0"},
        ).json()
        cidC = cC["conversation_id"]
        _rec("C", "start", cC)
        lastC = _step(
            client,
            cidC,
            staff_headers,
            "I am having severe chest pain and shortness of breath right now",
            "jc-1",
        )
        _rec("C", "urgent_symptom", lastC)
        print(f"   State: {lastC['current_state']} | Handoff Priority: {lastC['handoff_status']['priority']} | AckAt: {lastC['handoff_status']['acknowledged_at']}")
        print(f"   Guidance: {lastC['assistant_response']}")

        # === JOURNEY D: Post-Commit Failure -> RecoveryWorker -> Grounded Reference ===
        print("\n=== JOURNEY D: Reliability Recovery (Fault Injection + RecoveryWorker) ===")
        cD = client.post(
            "/api/v1/conversations",
            headers=staff_headers,
            json={"initial_message": "I want to book General Medicine", "message_id": "jd-0"},
        ).json()
        cidD = cD["conversation_id"]
        with factory() as s:
            pD = s.execute(
                select(Patient).where(Patient.hospital_id == hosp.id, Patient.mrn == "MRN-SYN-1007")
            ).scalar_one()
        for idx, (lbl, txt) in enumerate(
            [
                ("mrn", pD.mrn),
                ("dob", pD.date_of_birth.isoformat()),
                ("doc", "1"),
                ("slot", "1"),
            ],
            1,
        ):
            _step(client, cidD, staff_headers, txt, f"jd-{idx}")

        r_fault = _step(
            client,
            cidD,
            staff_headers,
            "Yes, confirm",
            "jd-confirm-fault",
            extra_headers={"X-CareLoop-Fault": "AFTER_COMMIT_BEFORE_READBACK"},
        )
        _rec("D", "fault_injected_confirm", r_fault)
        print(f"   After Fault: State={r_fault['current_state']} | ActionId={r_fault['recovery_status']['action_intent_id']}")

        worker = RecoveryWorker(factory, worker_id="p5-demo-worker")
        w_res = worker.run_once(abandoned_threshold_seconds=0)
        print(f"   RecoveryWorker Result: {json.dumps(w_res)}")

        r_status = _step(
            client,
            cidD,
            staff_headers,
            "Please check my booking status now",
            "jd-check-status",
        )
        _rec("D", "post_recovery_check", r_status)
        print(f"   After Recovery: State={r_status['current_state']} | Result={json.dumps(r_status['verified_action_result'])}")

        with factory() as s:
            pD_appts = s.execute(
                select(Appointment).where(
                    Appointment.hospital_id == hosp.id,
                    Appointment.patient_id == pD.id,
                    Appointment.status == "CONFIRMED",
                )
            ).scalars().all()
            print(f"   PostgreSQL Confirmed Appointments for pD: {len(pD_appts)}")

        total_tokens = sum(row["total_tokens"] for row in telemetry_log)
        ai_calls = [row for row in telemetry_log if row["ai_status"] == "ok"]
        avg_ai_ms = round(
            sum(r["ai_latency_ms"] for r in ai_calls) / max(1, len(ai_calls)), 1
        )
        avg_tool_ms = round(
            sum(r["tool_latency_ms"] for r in telemetry_log) / max(1, len(telemetry_log)), 1
        )
        avg_e2e_ms = round(
            sum(r["e2e_latency_ms"] for r in telemetry_log) / max(1, len(telemetry_log)), 1
        )
        print("\n=== TELEMETRY SUMMARY (LIVE GPT-5 NANO) ===")
        print(
            json.dumps(
                {
                    "live_gpt5_nano_turns": len(ai_calls),
                    "safety_bypass_turns": len(telemetry_log) - len(ai_calls),
                    "total_tokens_consumed": total_tokens,
                    "avg_ai_latency_ms": avg_ai_ms,
                    "avg_tool_latency_ms": avg_tool_ms,
                    "avg_e2e_latency_ms": avg_e2e_ms,
                    "turns": telemetry_log,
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
