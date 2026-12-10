"""Phase 3 integration and concurrency tests in an isolated PostgreSQL test schema.

Creates a temporary schema (`careloop_test_<uuid>`), runs Alembic `upgrade head` and
synthetic seeding inside that isolated schema only, overrides FastAPI's session factory
to target the isolated schema, verifies all Phase 3 endpoints/invariants/concurrency,
and drops only the temporary schema on teardown. Never mutates `public`.
"""

from __future__ import annotations

from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
import uuid
from zoneinfo import ZoneInfo

from alembic import command
from alembic.config import Config as AlembicConfig
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.core.auth import create_synthetic_demo_token
from app.core.config import Settings, get_settings
from app.db.seed import HOSPITAL_CODE, extend_synthetic_future_slots, seed_synthetic_hospital
from app.db.session import get_db_session_factory, normalize_database_url
from app.main import create_app
from app.models import (
    ActionIntent,
    Appointment,
    AppointmentSlot,
    AuditEvent,
    Department,
    Doctor,
    Hospital,
    Patient,
    PatientConsent,
    StaffProfile,
)

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_IST = ZoneInfo("Asia/Kolkata")


def _make_alembic_config(schema_name: str, db_url: str) -> AlembicConfig:
    cfg = AlembicConfig(str(_BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(_BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    cfg.cmd_opts = type("CmdOpts", (), {"x": [f"schema={schema_name}"]})()
    return cfg


@pytest.fixture(scope="module")
def phase3_env() -> Generator[dict[str, object], None, None]:
    """Provision isolated schema + seeded synthetic hospitals + FastAPI TestClient."""
    settings = get_settings()
    if not settings.is_database_configured or settings.database_url is None:
        pytest.skip("DATABASE_URL is not configured.")

    db_url = normalize_database_url(settings.database_url.get_secret_value())
    schema_name = f"careloop_test_p3_{uuid.uuid4().hex[:10]}"

    admin_engine = create_engine(
        db_url,
        poolclass=NullPool,
        connect_args={"connect_timeout": 10},
    )
    try:
        with admin_engine.connect() as conn:
            conn.execute(text("SELECT 1"))
            conn.execute(text(f'CREATE SCHEMA "{schema_name}"'))
            conn.commit()
    except Exception as exc:
        admin_engine.dispose()
        pytest.skip(f"PostgreSQL unreachable from current environment: {type(exc).__name__}")

    alembic_cfg = _make_alembic_config(schema_name, db_url)
    test_engine: Engine | None = None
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

        # Seed primary synthetic hospital (NavaCare)
        with factory() as s:
            seed_synthetic_hospital(s)

        # Create secondary synthetic hospital (Hospital B) for cross-tenant tests
        with factory() as s:
            with s.begin():
                hosp_b = Hospital(
                    code="OTHER-SYNTH-B",
                    name="Secondary Synthetic Clinic",
                    timezone="Asia/Kolkata",
                    is_synthetic=True,
                    is_active=True,
                )
                s.add(hosp_b)
                s.flush()
                dept_b = Department(
                    hospital_id=hosp_b.id,
                    code="GEN-B",
                    name="General B",
                    is_active=True,
                )
                s.add(dept_b)
                s.flush()
                staff_b = StaffProfile(
                    hospital_id=hosp_b.id,
                    department_id=dept_b.id,
                    staff_code="STF-B-001",
                    full_name="Hospital B Receptionist",
                    role="RECEPTIONIST",
                    is_active=True,
                )
                patient_b = Patient(
                    hospital_id=hosp_b.id,
                    mrn="MRN-B-001",
                    full_name="Hospital B Patient",
                    phone="+919800000999",
                    date_of_birth=date(1990, 5, 5),
                    is_synthetic=True,
                    is_active=True,
                )
                s.add_all([staff_b, patient_b])

                # Also add an inactive doctor and a past slot in Hospital A to test filtering
                hosp_a = s.execute(
                    select(Hospital).where(Hospital.code == HOSPITAL_CODE)
                ).scalar_one()
                dept_a = s.execute(
                    select(Department).where(
                        Department.hospital_id == hosp_a.id,
                        Department.code == "GEN-MED",
                    )
                ).scalar_one()
                doc_a = s.execute(
                    select(Doctor).where(
                        Doctor.hospital_id == hosp_a.id,
                        Doctor.department_id == dept_a.id,
                    )
                ).scalars().first()
                assert doc_a is not None
                inactive_doc = Doctor(
                    hospital_id=hosp_a.id,
                    department_id=dept_a.id,
                    employee_code="DOC-INACTIVE",
                    full_name="Dr. Inactive (Synthetic)",
                    specialization="General",
                    is_active=False,
                )
                past_start = datetime.now(_IST) - timedelta(days=1)
                past_slot = AppointmentSlot(
                    hospital_id=hosp_a.id,
                    department_id=dept_a.id,
                    doctor_id=doc_a.id,
                    slot_start=past_start,
                    slot_end=past_start + timedelta(minutes=20),
                    status="AVAILABLE",
                )
                blocked_start = datetime.now(_IST) + timedelta(days=5)
                blocked_slot = AppointmentSlot(
                    hospital_id=hosp_a.id,
                    department_id=dept_a.id,
                    doctor_id=doc_a.id,
                    slot_start=blocked_start,
                    slot_end=blocked_start + timedelta(minutes=20),
                    status="BLOCKED",
                )
                s.add_all([inactive_doc, past_slot, blocked_slot])

        app = create_app()
        app.dependency_overrides[get_db_session_factory] = lambda: factory

        with factory() as s:
            hosp_a = s.execute(
                select(Hospital).where(Hospital.code == HOSPITAL_CODE)
            ).scalar_one()
            hosp_b = s.execute(
                select(Hospital).where(Hospital.code == "OTHER-SYNTH-B")
            ).scalar_one()
            staff_a = s.execute(
                select(StaffProfile).where(
                    StaffProfile.hospital_id == hosp_a.id,
                    StaffProfile.staff_code == "STF-SYN-001",
                )
            ).scalar_one()
            nurse_a = s.execute(
                select(StaffProfile).where(
                    StaffProfile.hospital_id == hosp_a.id,
                    StaffProfile.staff_code == "STF-SYN-003",
                )
            ).scalar_one()
            staff_b = s.execute(
                select(StaffProfile).where(
                    StaffProfile.hospital_id == hosp_b.id,
                    StaffProfile.staff_code == "STF-B-001",
                )
            ).scalar_one()
            patient_a1 = s.execute(
                select(Patient).where(
                    Patient.hospital_id == hosp_a.id,
                    Patient.mrn == "MRN-SYN-1001",
                )
            ).scalar_one()
            patient_a2 = s.execute(
                select(Patient).where(
                    Patient.hospital_id == hosp_a.id,
                    Patient.mrn == "MRN-SYN-1002",
                )
            ).scalar_one()
            past_slot_row = s.execute(
                select(AppointmentSlot).where(
                    AppointmentSlot.hospital_id == hosp_a.id,
                    AppointmentSlot.slot_start < datetime.now(_IST),
                )
            ).scalar_one()
            blocked_slot_row = s.execute(
                select(AppointmentSlot).where(
                    AppointmentSlot.hospital_id == hosp_a.id,
                    AppointmentSlot.status == "BLOCKED",
                )
            ).scalar_one()

        staff_a_token = create_synthetic_demo_token(
            settings,
            hospital_id=hosp_a.id,
            actor_type="STAFF",
            actor_id=staff_a.id,
        )
        nurse_a_token = create_synthetic_demo_token(
            settings,
            hospital_id=hosp_a.id,
            actor_type="STAFF",
            actor_id=nurse_a.id,
        )
        staff_b_token = create_synthetic_demo_token(
            settings,
            hospital_id=hosp_b.id,
            actor_type="STAFF",
            actor_id=staff_b.id,
        )
        patient_a1_token = create_synthetic_demo_token(
            settings,
            hospital_id=hosp_a.id,
            actor_type="PATIENT",
            actor_id=patient_a1.id,
        )
        patient_a2_token = create_synthetic_demo_token(
            settings,
            hospital_id=hosp_a.id,
            actor_type="PATIENT",
            actor_id=patient_a2.id,
        )

        yield {
            "schema": schema_name,
            "engine": test_engine,
            "factory": factory,
            "app": app,
            "settings": settings,
            "client": TestClient(app),
            "hosp_a_id": hosp_a.id,
            "hosp_b_id": hosp_b.id,
            "patient_a1_id": patient_a1.id,
            "patient_a2_id": patient_a2.id,
            "past_slot_id": past_slot_row.id,
            "past_slot_dept_id": past_slot_row.department_id,
            "past_slot_doc_id": past_slot_row.doctor_id,
            "blocked_slot_id": blocked_slot_row.id,
            "staff_a_headers": {"Authorization": f"Bearer {staff_a_token}"},
            "nurse_a_headers": {"Authorization": f"Bearer {nurse_a_token}"},
            "staff_b_headers": {"Authorization": f"Bearer {staff_b_token}"},
            "patient_a1_headers": {"Authorization": f"Bearer {patient_a1_token}"},
            "patient_a2_headers": {"Authorization": f"Bearer {patient_a2_token}"},
        }
    finally:
        if test_engine is not None:
            test_engine.dispose()
        for attempt in range(3):
            try:
                with admin_engine.connect() as conn:
                    conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE'))
                    conn.commit()
                break
            except Exception:
                if attempt == 2:
                    pass
                import time
                time.sleep(1)
        admin_engine.dispose()


def _pick_future_available_slot(
    client: TestClient,
    hospital_id: uuid.UUID,
    *,
    doctor_id: uuid.UUID | None = None,
    offset: int = 0,
) -> dict:
    params = {"hospital_id": str(hospital_id)}
    if doctor_id is not None:
        params["doctor_id"] = str(doctor_id)
    resp = client.get("/api/v1/slots", params=params)
    assert resp.status_code == 200
    items = resp.json()["items"]
    assert len(items) > offset
    return items[offset]


def test_discovery_hospitals_departments_doctors_and_slots(phase3_env: dict) -> None:
    client: TestClient = phase3_env["client"]
    hosp_a_id: uuid.UUID = phase3_env["hosp_a_id"]

    # Hospitals
    h_resp = client.get("/api/v1/hospitals", params={"code": HOSPITAL_CODE})
    assert h_resp.status_code == 200
    assert h_resp.json()["total"] == 1
    assert h_resp.json()["items"][0]["timezone"] == "Asia/Kolkata"

    # Departments
    d_resp = client.get("/api/v1/departments", params={"hospital_id": str(hosp_a_id)})
    assert d_resp.status_code == 200
    assert d_resp.json()["total"] == 6
    cardio = next(d for d in d_resp.json()["items"] if d["code"] == "CARDIO")

    # Doctors (filtered by department + language; inactive doctor excluded)
    doc_resp = client.get(
        "/api/v1/doctors",
        params={"hospital_id": str(hosp_a_id), "department_id": cardio["id"], "language": "kn"},
    )
    assert doc_resp.status_code == 200
    assert doc_resp.json()["total"] == 1
    assert "DOC-SYN-003" == doc_resp.json()["items"][0]["employee_code"]

    all_docs = client.get("/api/v1/doctors", params={"hospital_id": str(hosp_a_id)})
    assert all_docs.json()["total"] == 12
    assert all(d["employee_code"] != "DOC-INACTIVE" for d in all_docs.json()["items"])

    # Future available slots only (Asia/Kolkata, past & blocked excluded)
    slots_resp = client.get("/api/v1/slots", params={"hospital_id": str(hosp_a_id)})
    assert slots_resp.status_code == 200
    slots = slots_resp.json()["items"]
    assert len(slots) == 144
    slot_ids = {s["id"] for s in slots}
    assert str(phase3_env["past_slot_id"]) not in slot_ids
    assert str(phase3_env["blocked_slot_id"]) not in slot_ids
    assert all(s["status"] == "AVAILABLE" and "+05:30" in s["slot_start"] for s in slots)

    # Date filter in Asia/Kolkata
    first_date = slots[0]["slot_start"][:10]
    by_date = client.get(
        "/api/v1/slots",
        params={"hospital_id": str(hosp_a_id), "date": first_date},
    )
    assert by_date.status_code == 200
    assert by_date.json()["total"] == 48
    assert all(s["slot_start"].startswith(first_date) for s in by_date.json()["items"])


def test_patient_registration_validation_duplicate_and_consent(phase3_env: dict) -> None:
    client: TestClient = phase3_env["client"]
    hosp_a_id: uuid.UUID = phase3_env["hosp_a_id"]
    staff_headers: dict = phase3_env["staff_a_headers"]

    # Unauthenticated request fails closed
    unauth = client.post(
        "/api/v1/patients",
        json={"hospital_id": str(hosp_a_id), "full_name": "Anon User", "phone": "+919999900001"},
    )
    assert unauth.status_code == 401
    assert unauth.json()["error"]["code"] == "UNAUTHENTICATED"

    # Patient actor cannot register new patients
    forbidden = client.post(
        "/api/v1/patients",
        headers=phase3_env["patient_a1_headers"],
        json={"hospital_id": str(hosp_a_id), "full_name": "Unauthorized", "phone": "+919999900001"},
    )
    assert forbidden.status_code == 403

    # Non-synthetic rejected
    non_synth = client.post(
        "/api/v1/patients",
        headers=staff_headers,
        json={
            "hospital_id": str(hosp_a_id),
            "full_name": "Real Patient",
            "phone": "+919999900002",
            "is_synthetic": False,
        },
    )
    assert non_synth.status_code == 422

    # Valid registration with consent
    unique_phone = f"+9197{uuid.uuid4().hex[:8]}"
    reg_payload = {
        "hospital_id": str(hosp_a_id),
        "full_name": "Rohan Demo (Synthetic)",
        "phone": "+91 97000 12345",
        "date_of_birth": "1992-06-15",
        "preferred_language": "en",
        "consents": [
            {
                "consent_type": "APPOINTMENT_ORCHESTRATION",
                "status": "GRANTED",
                "policy_version": "v1",
                "channel": "DESK",
            }
        ],
    }
    reg_resp = client.post("/api/v1/patients", headers=staff_headers, json=reg_payload)
    assert reg_resp.status_code == 201
    body = reg_resp.json()
    assert body["patient"]["is_synthetic"] is True
    assert len(body["consents"]) == 1
    assert body["consents"][0]["status"] == "GRANTED"

    # Duplicate phone rejected with 409
    dup_resp = client.post("/api/v1/patients", headers=staff_headers, json=reg_payload)
    assert dup_resp.status_code == 409
    assert dup_resp.json()["error"]["code"] == "DUPLICATE_PATIENT"
    assert unique_phone != body["patient"]["phone"]


def test_patient_identification_boundaries_and_authorization(phase3_env: dict) -> None:
    client: TestClient = phase3_env["client"]
    hosp_a_id: uuid.UUID = phase3_env["hosp_a_id"]
    staff_headers: dict = phase3_env["staff_a_headers"]

    # Unauthenticated denied
    assert (
        client.post(
            "/api/v1/patients/identify",
            json={"hospital_id": str(hosp_a_id), "mrn": "MRN-SYN-1001", "date_of_birth": "1991-04-12"},
        ).status_code
        == 401
    )

    # Name-only lookup strictly rejected
    name_only = client.post(
        "/api/v1/patients/identify",
        headers=staff_headers,
        json={"hospital_id": str(hosp_a_id), "full_name": "Aditi Sharma (Synthetic)"},
    )
    assert name_only.status_code == 422
    assert name_only.json()["error"]["code"] == "INVALID_INPUT"

    # Wrong DOB returns 404 without disclosing patient details
    wrong_dob = client.post(
        "/api/v1/patients/identify",
        headers=staff_headers,
        json={"hospital_id": str(hosp_a_id), "phone": "+91-90000-10001", "date_of_birth": "1999-01-01"},
    )
    assert wrong_dob.status_code == 404
    assert wrong_dob.json()["error"]["code"] == "PATIENT_NOT_FOUND"

    # Valid multi-factor match
    ok = client.post(
        "/api/v1/patients/identify",
        headers=staff_headers,
        json={"hospital_id": str(hosp_a_id), "phone": "+919000010001", "date_of_birth": "1991-04-12"},
    )
    assert ok.status_code == 200
    assert ok.json()["verified"] is True
    assert ok.json()["verification_level"] == "SYNTHETIC_DEMO_MULTI_FACTOR"
    assert ok.json()["patient"]["mrn"] == "MRN-SYN-1001"

    # Patient A1 cannot identify Patient A2
    cross_patient = client.post(
        "/api/v1/patients/identify",
        headers=phase3_env["patient_a1_headers"],
        json={"hospital_id": str(hosp_a_id), "mrn": "MRN-SYN-1002", "date_of_birth": "1985-08-23"},
    )
    assert cross_patient.status_code == 403
    assert cross_patient.json()["error"]["code"] == "UNAUTHORIZED"


def test_atomic_booking_readback_idempotency_and_errors(phase3_env: dict) -> None:
    client: TestClient = phase3_env["client"]
    factory: sessionmaker[Session] = phase3_env["factory"]
    hosp_a_id: uuid.UUID = phase3_env["hosp_a_id"]
    patient_id: uuid.UUID = phase3_env["patient_a1_id"]
    staff_headers: dict = phase3_env["staff_a_headers"]

    slot = _pick_future_available_slot(client, hosp_a_id, offset=0)
    idem_key = f"book-{uuid.uuid4().hex}"
    booking_payload = {
        "hospital_id": str(hosp_a_id),
        "patient_id": str(patient_id),
        "department_id": slot["department_id"],
        "doctor_id": slot["doctor_id"],
        "slot_id": slot["id"],
        "reason_for_visit": "Routine consultation",
    }

    # Missing idempotency key rejected
    no_key = client.post("/api/v1/appointments", headers=staff_headers, json=booking_payload)
    assert no_key.status_code == 422

    # Successful booking + fresh read-back verification
    resp = client.post(
        "/api/v1/appointments",
        headers={**staff_headers, "Idempotency-Key": idem_key},
        json=booking_payload,
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["verified"] is True
    assert data["verification_status"] == "VERIFIED_COMMITTED"
    assert data["idempotent_replay"] is False
    appt_id = data["appointment"]["id"]
    assert data["appointment"]["status"] == "CONFIRMED"
    assert data["appointment"]["slot"]["status"] == "BOOKED"

    # Verify DB state directly: slot BOOKED, ActionIntent VERIFIED_COMMITTED, AuditEvent recorded
    with factory() as s:
        intent = s.execute(
            select(ActionIntent).where(ActionIntent.idempotency_key == idem_key)
        ).scalar_one()
        assert intent.execution_status == "VERIFIED_COMMITTED"
        assert intent.verified_at is not None
        audit = s.execute(
            select(AuditEvent).where(
                AuditEvent.entity_id == uuid.UUID(appt_id),
                AuditEvent.event_type == "APPOINTMENT_BOOKED",
            )
        ).scalar_one()
        assert audit.idempotency_key == idem_key

    # Identical idempotent retry returns original outcome without duplicating
    replay = client.post(
        "/api/v1/appointments",
        headers={**staff_headers, "Idempotency-Key": idem_key},
        json=booking_payload,
    )
    assert replay.status_code == 200
    assert replay.json()["idempotent_replay"] is True
    assert replay.json()["appointment"]["id"] == appt_id

    # Same idempotency key with different payload returns 409 conflict
    slot_other = _pick_future_available_slot(client, hosp_a_id, offset=1)
    conflict = client.post(
        "/api/v1/appointments",
        headers={**staff_headers, "Idempotency-Key": idem_key},
        json={**booking_payload, "slot_id": slot_other["id"]},
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"

    # GET /api/v1/appointments/{id} works for staff and owning patient
    get_resp = client.get(f"/api/v1/appointments/{appt_id}", headers=phase3_env["patient_a1_headers"])
    assert get_resp.status_code == 200
    assert get_resp.json()["booking_reference"] == data["appointment"]["booking_reference"]

    # Another patient in same hospital denied 403
    assert (
        client.get(
            f"/api/v1/appointments/{appt_id}", headers=phase3_env["patient_a2_headers"]
        ).status_code
        == 403
    )

    # Cross-hospital staff denied 403
    assert (
        client.get(
            f"/api/v1/appointments/{appt_id}", headers=phase3_env["staff_b_headers"]
        ).status_code
        == 403
    )

    # Unavailable slot (past, blocked, already booked) rejected with 409
    assert (
        client.post(
            "/api/v1/appointments",
            headers={**staff_headers, "Idempotency-Key": f"past-{uuid.uuid4().hex}"},
            json={
                "hospital_id": str(hosp_a_id),
                "patient_id": str(phase3_env["patient_a2_id"]),
                "department_id": str(phase3_env["past_slot_dept_id"]),
                "doctor_id": str(phase3_env["past_slot_doc_id"]),
                "slot_id": str(phase3_env["past_slot_id"]),
            },
        ).status_code
        == 409
    )
    assert (
        client.post(
            "/api/v1/appointments",
            headers={**staff_headers, "Idempotency-Key": f"blk-{uuid.uuid4().hex}"},
            json={
                "hospital_id": str(hosp_a_id),
                "patient_id": str(phase3_env["patient_a2_id"]),
                "department_id": str(phase3_env["past_slot_dept_id"]),
                "doctor_id": str(phase3_env["past_slot_doc_id"]),
                "slot_id": str(phase3_env["blocked_slot_id"]),
            },
        ).status_code
        == 409
    )
    assert (
        client.post(
            "/api/v1/appointments",
            headers={**staff_headers, "Idempotency-Key": f"booked-{uuid.uuid4().hex}"},
            json={**booking_payload, "patient_id": str(phase3_env["patient_a2_id"]), "slot_id": slot["id"]},
        ).status_code
        == 409
    )

    # Invalid department/doctor relationship rejected
    wrong_dept = next(
        d["id"]
        for d in client.get("/api/v1/departments", params={"hospital_id": str(hosp_a_id)}).json()["items"]
        if d["id"] != slot["department_id"]
    )
    rel_err = client.post(
        "/api/v1/appointments",
        headers={**staff_headers, "Idempotency-Key": f"rel-{uuid.uuid4().hex}"},
        json={**booking_payload, "department_id": wrong_dept},
    )
    assert rel_err.status_code == 404
    assert rel_err.json()["error"]["code"] == "DOCTOR_NOT_FOUND"

    # Cleanup via cancel so patient_a1 is free for later tests
    cancel_resp = client.post(
        f"/api/v1/appointments/{appt_id}/cancel",
        headers={**staff_headers, "Idempotency-Key": f"clean-{uuid.uuid4().hex}"},
        json={"cancellation_reason": "Test cleanup"},
    )
    assert cancel_resp.status_code == 200


def test_concurrent_booking_single_capacity_slot(phase3_env: dict) -> None:
    """Actual concurrent threads with independent DB sessions: exactly 1 succeeds."""
    client: TestClient = phase3_env["client"]
    factory: sessionmaker[Session] = phase3_env["factory"]
    hosp_a_id: uuid.UUID = phase3_env["hosp_a_id"]
    staff_headers: dict = phase3_env["staff_a_headers"]

    # Pick a fresh doctor & slot not used by other patients
    docs = client.get("/api/v1/doctors", params={"hospital_id": str(hosp_a_id)}).json()["items"]
    target_doc = docs[2]
    slot = _pick_future_available_slot(
        client, hosp_a_id, doctor_id=uuid.UUID(target_doc["id"]), offset=0
    )

    # Register 4 fresh synthetic patients so duplicate-patient-doctor rule does not confound slot contention
    patient_ids: list[str] = []
    for idx in range(4):
        p_resp = client.post(
            "/api/v1/patients",
            headers=staff_headers,
            json={
                "hospital_id": str(hosp_a_id),
                "full_name": f"Concurrent Patient {idx} (Synthetic)",
                "phone": f"+91961110{uuid.uuid4().hex[:4].replace('a','1').replace('b','2').replace('c','3').replace('d','4').replace('e','5').replace('f','6')}",
            },
        )
        assert p_resp.status_code == 201
        patient_ids.append(p_resp.json()["patient"]["id"])

    def _attempt(idx: int) -> tuple[int, dict]:
        # Each thread gets its own TestClient hitting the shared FastAPI app & independent DB sessions
        local_client = TestClient(phase3_env["app"])
        r = local_client.post(
            "/api/v1/appointments",
            headers={**staff_headers, "Idempotency-Key": f"conc-{uuid.uuid4().hex}-{idx}"},
            json={
                "hospital_id": str(hosp_a_id),
                "patient_id": patient_ids[idx],
                "department_id": slot["department_id"],
                "doctor_id": slot["doctor_id"],
                "slot_id": slot["id"],
            },
        )
        return r.status_code, r.json()

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_attempt, range(4)))

    successes = [res for code, res in results if code == 201]
    conflicts = [res for code, res in results if code == 409]
    assert len(successes) == 1, f"Expected 1 success, got results={results}"
    assert len(conflicts) == 3, f"Expected 3 conflicts, got results={results}"

    with factory() as s:
        confirmed_count = len(
            s.execute(
                select(Appointment).where(
                    Appointment.slot_id == uuid.UUID(slot["id"]),
                    Appointment.status == "CONFIRMED",
                )
            )
            .scalars()
            .all()
        )
        assert confirmed_count == 1


def test_reschedule_cancel_rollback_and_unknown_outcome(phase3_env: dict) -> None:
    client: TestClient = phase3_env["client"]
    factory: sessionmaker[Session] = phase3_env["factory"]
    hosp_a_id: uuid.UUID = phase3_env["hosp_a_id"]
    patient_id: uuid.UUID = phase3_env["patient_a2_id"]
    staff_headers: dict = phase3_env["staff_a_headers"]

    docs = client.get("/api/v1/doctors", params={"hospital_id": str(hosp_a_id)}).json()["items"]
    doc = docs[4]
    slot1 = _pick_future_available_slot(client, hosp_a_id, doctor_id=uuid.UUID(doc["id"]), offset=0)
    slot2 = _pick_future_available_slot(client, hosp_a_id, doctor_id=uuid.UUID(doc["id"]), offset=1)

    # Book slot1
    book_resp = client.post(
        "/api/v1/appointments",
        headers={**staff_headers, "Idempotency-Key": f"rbook-{uuid.uuid4().hex}"},
        json={
            "hospital_id": str(hosp_a_id),
            "patient_id": str(patient_id),
            "department_id": slot1["department_id"],
            "doctor_id": slot1["doctor_id"],
            "slot_id": slot1["id"],
        },
    )
    assert book_resp.status_code == 201, book_resp.text
    appt1_id = book_resp.json()["appointment"]["id"]

    # Failed rescheduling (to blocked slot) preserves original CONFIRMED appointment & BOOKED slot1
    bad_resched = client.post(
        f"/api/v1/appointments/{appt1_id}/reschedule",
        headers={**staff_headers, "Idempotency-Key": f"badres-{uuid.uuid4().hex}"},
        json={"new_slot_id": str(phase3_env["blocked_slot_id"])},
    )
    assert bad_resched.status_code == 409
    check_orig = client.get(f"/api/v1/appointments/{appt1_id}", headers=staff_headers)
    assert check_orig.status_code == 200
    assert check_orig.json()["status"] == "CONFIRMED"
    assert check_orig.json()["slot"]["status"] == "BOOKED"

    # Successful rescheduling to slot2
    resched_key = f"goodres-{uuid.uuid4().hex}"
    resched_resp = client.post(
        f"/api/v1/appointments/{appt1_id}/reschedule",
        headers={**staff_headers, "Idempotency-Key": resched_key},
        json={"new_slot_id": slot2["id"], "reason": "Morning preferred"},
    )
    assert resched_resp.status_code == 200
    r_data = resched_resp.json()
    assert r_data["verified"] is True
    assert r_data["previous_appointment_id"] == appt1_id
    assert r_data["previous_status"] == "RESCHEDULED"
    assert r_data["released_slot_id"] == slot1["id"]
    appt2_id = r_data["appointment"]["id"]
    assert r_data["appointment"]["rescheduled_from_appointment_id"] == appt1_id
    assert r_data["appointment"]["slot"]["id"] == slot2["id"]
    assert r_data["appointment"]["slot"]["status"] == "BOOKED"

    # Slot1 is now AVAILABLE again in discovery
    available_ids = {
        s["id"]
        for s in client.get(
            "/api/v1/slots",
            params={"hospital_id": str(hosp_a_id), "doctor_id": doc["id"]},
        ).json()["items"]
    }
    assert slot1["id"] in available_ids
    assert slot2["id"] not in available_ids

    # Successful cancellation + idempotent repeat + non-idempotent repeat rejection
    cancel_key = f"can-{uuid.uuid4().hex}"
    cancel_resp = client.post(
        f"/api/v1/appointments/{appt2_id}/cancel",
        headers={**staff_headers, "Idempotency-Key": cancel_key},
        json={"cancellation_reason": "Travel conflict"},
    )
    assert cancel_resp.status_code == 200
    c_data = cancel_resp.json()
    assert c_data["verified"] is True
    assert c_data["released_slot_id"] == slot2["id"]
    assert c_data["appointment"]["status"] == "CANCELLED"
    assert c_data["appointment"]["slot"]["status"] == "AVAILABLE"

    # Repeated cancellation with same key returns idempotent outcome
    repeat_same = client.post(
        f"/api/v1/appointments/{appt2_id}/cancel",
        headers={**staff_headers, "Idempotency-Key": cancel_key},
        json={"cancellation_reason": "Travel conflict"},
    )
    assert repeat_same.status_code == 200
    assert repeat_same.json()["idempotent_replay"] is True

    # Repeated cancellation with a NEW key rejects ineligible state
    repeat_new = client.post(
        f"/api/v1/appointments/{appt2_id}/cancel",
        headers={**staff_headers, "Idempotency-Key": f"can2-{uuid.uuid4().hex}"},
        json={"cancellation_reason": "Duplicate"},
    )
    assert repeat_new.status_code == 409
    assert repeat_new.json()["error"]["code"] == "APPOINTMENT_STATE_INVALID"

    # Simulated transaction rollback mid-TX1 leaves no orphaned slot reservation
    slot3 = _pick_future_available_slot(client, hosp_a_id, doctor_id=uuid.UUID(doc["id"]), offset=0)
    with patch(
        "app.repositories.appointment_repository.AppointmentRepository.add_audit_event",
        side_effect=RuntimeError("Simulated failure before commit"),
    ):
        with pytest.raises(RuntimeError):
            client.post(
                "/api/v1/appointments",
                headers={**staff_headers, "Idempotency-Key": f"rb-{uuid.uuid4().hex}"},
                json={
                    "hospital_id": str(hosp_a_id),
                    "patient_id": str(patient_id),
                    "department_id": slot3["department_id"],
                    "doctor_id": slot3["doctor_id"],
                    "slot_id": slot3["id"],
                },
            )
    with factory() as s:
        s3 = s.get(AppointmentSlot, uuid.UUID(slot3["id"]))
        assert s3 is not None and s3.status == "AVAILABLE"

    # Simulated post-commit readback failure returns 503 UNKNOWN_TRANSACTION_OUTCOME & marks COMMIT_UNKNOWN
    unk_key = f"unk-{uuid.uuid4().hex}"
    with patch(
        "app.services.appointment_service.AppointmentService._verify_booking_readback",
        side_effect=RuntimeError("Readback network glitch"),
    ):
        unk_resp = client.post(
            "/api/v1/appointments",
            headers={**staff_headers, "Idempotency-Key": unk_key},
            json={
                "hospital_id": str(hosp_a_id),
                "patient_id": str(patient_id),
                "department_id": slot3["department_id"],
                "doctor_id": slot3["doctor_id"],
                "slot_id": slot3["id"],
            },
        )
    assert unk_resp.status_code == 503
    assert unk_resp.json()["error"]["code"] == "UNKNOWN_TRANSACTION_OUTCOME"
    with factory() as s:
        intent = s.execute(
            select(ActionIntent).where(ActionIntent.idempotency_key == unk_key)
        ).scalar_one()
        assert intent.execution_status == "COMMIT_UNKNOWN"


def test_security_boundaries_db_outage_and_demo_slot_utility(phase3_env: dict) -> None:
    client: TestClient = phase3_env["client"]
    factory: sessionmaker[Session] = phase3_env["factory"]
    hosp_a_id: uuid.UUID = phase3_env["hosp_a_id"]

    # Demo auth disabled outside development/test
    prod_settings = Settings(
        _env_file=None,
        app_env="production",
        database_url="postgresql+psycopg://user:SuperSecretPass@127.0.0.1:5432/db",
    )
    prod_app = create_app()
    prod_app.dependency_overrides[get_settings] = lambda: prod_settings
    prod_client = TestClient(prod_app)
    r_prod = prod_client.post(
        "/api/v1/patients",
        headers=phase3_env["staff_a_headers"],
        json={"hospital_id": str(hosp_a_id), "full_name": "Blocked", "phone": "+919888877777"},
    )
    assert r_prod.status_code == 401

    # Arbitrary client headers without valid Bearer token are rejected
    spoof = client.post(
        "/api/v1/patients",
        headers={"X-Hospital-Id": str(hosp_a_id), "X-Role": "SUPERVISOR"},
        json={"hospital_id": str(hosp_a_id), "full_name": "Spoofed", "phone": "+919888877777"},
    )
    assert spoof.status_code == 401

    # Nurse role lacks patients:register permission -> 403
    nurse_reg = client.post(
        "/api/v1/patients",
        headers=phase3_env["nurse_a_headers"],
        json={"hospital_id": str(hosp_a_id), "full_name": "NurseBlocked", "phone": "+919888877778"},
    )
    assert nurse_reg.status_code == 403

    # Database unavailable error never leaks connection strings or passwords
    bad_engine = create_engine(
        "postgresql+psycopg://leak_user:VerySecretPass123@127.0.0.1:59999/careloop",
        poolclass=NullPool,
        connect_args={"connect_timeout": 1},
    )
    try:
        bad_factory = sessionmaker(bind=bad_engine, class_=Session)
        outage_app = create_app()
        outage_app.dependency_overrides[get_db_session_factory] = lambda: bad_factory
        outage_client = TestClient(outage_app)
        db_err = outage_client.get("/api/v1/hospitals")
        assert db_err.status_code == 503
        assert db_err.json()["error"]["code"] == "DATABASE_UNAVAILABLE"
        assert "VerySecretPass123" not in db_err.text
        assert "leak_user" not in db_err.text
    finally:
        bad_engine.dispose()

    # Non-destructive demo slot utility inserts future slots idempotently without modifying existing ones
    far_anchor = datetime.now(_IST).date() + timedelta(days=10)
    with factory() as s:
        inserted1 = extend_synthetic_future_slots(s, days_ahead=1, anchor_date=far_anchor)
        inserted2 = extend_synthetic_future_slots(s, days_ahead=1, anchor_date=far_anchor)
    assert inserted1 == 48
    assert inserted2 == 0
