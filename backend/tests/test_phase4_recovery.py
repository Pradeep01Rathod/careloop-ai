"""Phase 4 integration, fault-injection, worker, and reconciliation tests in isolated schema."""

from __future__ import annotations

from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
import random
import time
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
from app.core.fault_injection import active_fault_scope
from app.db.base import utc_now
from app.db.seed import HOSPITAL_CODE, seed_synthetic_hospital
from app.db.session import get_db_session_factory, managed_transaction, normalize_database_url
from app.main import create_app
from app.models import (
    ActionIntent,
    Appointment,
    AppointmentSlot,
    AuditEvent,
    Department,
    Doctor,
    HandoffTask,
    Hospital,
    Patient,
    PatientJourney,
    RecoveryTask,
    StaffProfile,
)
from app.repositories.recovery_repository import RecoveryRepository
from app.services.recovery_service import RecoveryService, compute_backoff_seconds
from app.workers.recovery_worker import RecoveryWorker

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_IST = ZoneInfo("Asia/Kolkata")


def _make_alembic_config(schema_name: str, db_url: str) -> AlembicConfig:
    cfg = AlembicConfig(str(_BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(_BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    cfg.cmd_opts = type("CmdOpts", (), {"x": [f"schema={schema_name}"]})()
    return cfg


@pytest.fixture(scope="module")
def phase4_env() -> Generator[dict[str, object], None, None]:
    """Provision isolated schema + seeded synthetic hospital + secondary tenant."""
    settings = get_settings()
    if not settings.is_database_configured or settings.database_url is None:
        pytest.skip("DATABASE_URL is not configured.")

    db_url = normalize_database_url(settings.database_url.get_secret_value())
    schema_name = f"careloop_test_p4_{uuid.uuid4().hex[:10]}"

    admin_engine = create_engine(
        db_url, poolclass=NullPool, connect_args={"connect_timeout": 5}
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

        with factory() as s:
            seed_synthetic_hospital(s)

        # Add Hospital B for tenant-isolation checks
        with factory() as s:
            with s.begin():
                hosp_b = Hospital(
                    code="P4-SYNTH-B",
                    name="Phase 4 Secondary Clinic",
                    timezone="Asia/Kolkata",
                    is_synthetic=True,
                    is_active=True,
                )
                s.add(hosp_b)
                s.flush()
                dept_b = Department(
                    hospital_id=hosp_b.id, code="GEN-B", name="General B", is_active=True
                )
                s.add(dept_b)
                s.flush()
                staff_b = StaffProfile(
                    hospital_id=hosp_b.id,
                    department_id=dept_b.id,
                    staff_code="STF-B-P4",
                    full_name="Hosp B Supervisor",
                    role="SUPERVISOR",
                    is_active=True,
                )
                s.add(staff_b)

        app = create_app()
        app.dependency_overrides[get_db_session_factory] = lambda: factory

        with factory() as s:
            hosp_a = s.execute(
                select(Hospital).where(Hospital.code == HOSPITAL_CODE)
            ).scalar_one()
            hosp_b = s.execute(
                select(Hospital).where(Hospital.code == "P4-SYNTH-B")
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
                    StaffProfile.staff_code == "STF-B-P4",
                )
            ).scalar_one()
            patients_a = list(
                s.execute(
                    select(Patient)
                    .where(Patient.hospital_id == hosp_a.id)
                    .order_by(Patient.mrn.asc())
                )
                .scalars()
                .all()
            )
            doctors_a = list(
                s.execute(
                    select(Doctor)
                    .where(Doctor.hospital_id == hosp_a.id)
                    .order_by(Doctor.employee_code.asc())
                )
                .scalars()
                .all()
            )

        staff_a_tok = create_synthetic_demo_token(
            settings, hospital_id=hosp_a.id, actor_type="STAFF", actor_id=staff_a.id
        )
        nurse_a_tok = create_synthetic_demo_token(
            settings, hospital_id=hosp_a.id, actor_type="STAFF", actor_id=nurse_a.id
        )
        staff_b_tok = create_synthetic_demo_token(
            settings, hospital_id=hosp_b.id, actor_type="STAFF", actor_id=staff_b.id
        )
        patient_tok = create_synthetic_demo_token(
            settings,
            hospital_id=hosp_a.id,
            actor_type="PATIENT",
            actor_id=patients_a[0].id,
        )
        other_patient_tok = create_synthetic_demo_token(
            settings,
            hospital_id=hosp_a.id,
            actor_type="PATIENT",
            actor_id=patients_a[1].id,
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
            "patients_a": [p.id for p in patients_a],
            "doctors_a": doctors_a,
            "staff_a_headers": {"Authorization": f"Bearer {staff_a_tok}"},
            "nurse_a_headers": {"Authorization": f"Bearer {nurse_a_tok}"},
            "staff_b_headers": {"Authorization": f"Bearer {staff_b_tok}"},
            "patient_a0_headers": {"Authorization": f"Bearer {patient_tok}"},
            "patient_a1_headers": {"Authorization": f"Bearer {other_patient_tok}"},
        }
    finally:
        if test_engine is not None:
            test_engine.dispose()
        with admin_engine.connect() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE'))
            conn.commit()
        admin_engine.dispose()


def _create_fresh_patient_and_slot(
    client: TestClient,
    factory: sessionmaker[Session],
    hosp_id: uuid.UUID,
    staff_headers: dict[str, str],
    doctor: Doctor,
    *,
    day_offset: int = 10,
) -> tuple[uuid.UUID, uuid.UUID]:
    """Provision a clean patient and future slot inside isolated schema for deterministic tests."""
    digits = str(uuid.uuid4().int)[:8]
    p_resp = client.post(
        "/api/v1/patients",
        headers=staff_headers,
        json={
            "hospital_id": str(hosp_id),
            "full_name": f"P4 Patient {digits} (Synthetic)",
            "phone": f"+9195{digits}",
        },
    )
    assert p_resp.status_code == 201, p_resp.text
    patient_id = uuid.UUID(p_resp.json()["patient"]["id"])

    slot_start = datetime.now(_IST) + timedelta(
        days=day_offset, hours=random.randint(1, 5), minutes=random.randint(1, 55)
    )
    with factory() as s:
        with managed_transaction(s):
            slot = AppointmentSlot(
                hospital_id=hosp_id,
                department_id=doctor.department_id,
                doctor_id=doctor.id,
                slot_start=slot_start,
                slot_end=slot_start + timedelta(minutes=doctor.consultation_duration_minutes),
                status="AVAILABLE",
            )
            s.add(slot)
            s.flush()
            slot_id = slot.id
    return patient_id, slot_id


def test_durable_action_intent_before_tx_and_after_readback_loss(phase4_env: dict) -> None:
    client: TestClient = phase4_env["client"]
    factory: sessionmaker[Session] = phase4_env["factory"]
    hosp_id: uuid.UUID = phase4_env["hosp_a_id"]
    staff_headers: dict = phase4_env["staff_a_headers"]
    doc: Doctor = phase4_env["doctors_a"][0]

    # 1. BEFORE_TX fault leaves durable ActionIntent + RecoveryTask; worker completes booking safely
    patient_id, slot_id = _create_fresh_patient_and_slot(
        client, factory, hosp_id, staff_headers, doc
    )
    key_before = f"p4-btx-{uuid.uuid4().hex}"
    payload = {
        "hospital_id": str(hosp_id),
        "patient_id": str(patient_id),
        "department_id": str(doc.department_id),
        "doctor_id": str(doc.id),
        "slot_id": str(slot_id),
        "reason_for_visit": "BEFORE_TX durability check",
    }
    r1 = client.post(
        "/api/v1/appointments",
        headers={**staff_headers, "Idempotency-Key": key_before, "X-CareLoop-Fault": "BEFORE_TX"},
        json=payload,
    )
    assert r1.status_code == 503
    assert r1.json()["error"]["code"] == "UNKNOWN_TRANSACTION_OUTCOME"
    action_id = r1.json()["error"]["details"]["action_intent_id"]

    # Check GET /api/v1/actions/{action_id} shows COMMIT_UNKNOWN + linked recovery task
    act_resp = client.get(f"/api/v1/actions/{action_id}", headers=staff_headers)
    assert act_resp.status_code == 200
    assert act_resp.json()["execution_status"] == "COMMIT_UNKNOWN"
    assert act_resp.json()["recovery_task"]["resolution_status"] == "PENDING"

    # Worker reconciles BEFORE_TX -> executes safe retry -> VERIFIED_COMMITTED
    worker = RecoveryWorker(factory, worker_id="test-worker-btx")
    cycle = worker.run_once(abandoned_threshold_seconds=0)
    assert cycle["claimed"] >= 1

    # Client repeats original request -> gets original confirmed booking!
    replay = client.post(
        "/api/v1/appointments",
        headers={**staff_headers, "Idempotency-Key": key_before},
        json=payload,
    )
    assert replay.status_code == 200
    assert replay.json()["idempotent_replay"] is True
    assert replay.json()["appointment"]["status"] == "CONFIRMED"

    # 2. AFTER_READBACK_BEFORE_RESPONSE: verified in DB, response dropped -> replay succeeds cleanly
    p2, s2 = _create_fresh_patient_and_slot(client, factory, hosp_id, staff_headers, doc)
    key_lost = f"p4-lostresp-{uuid.uuid4().hex}"
    p2_body = {
        "hospital_id": str(hosp_id),
        "patient_id": str(p2),
        "department_id": str(doc.department_id),
        "doctor_id": str(doc.id),
        "slot_id": str(s2),
    }
    r2 = client.post(
        "/api/v1/appointments",
        headers={
            **staff_headers,
            "Idempotency-Key": key_lost,
            "X-CareLoop-Fault": "AFTER_READBACK_BEFORE_RESPONSE",
        },
        json=p2_body,
    )
    assert r2.status_code == 503
    r2_replay = client.post(
        "/api/v1/appointments",
        headers={**staff_headers, "Idempotency-Key": key_lost},
        json=p2_body,
    )
    assert r2_replay.status_code == 200
    assert r2_replay.json()["appointment"]["status"] == "CONFIRMED"
    assert r2_replay.json()["idempotent_replay"] is True


def test_before_commit_rollback_and_after_commit_readback_recovery(phase4_env: dict) -> None:
    client: TestClient = phase4_env["client"]
    factory: sessionmaker[Session] = phase4_env["factory"]
    hosp_id: uuid.UUID = phase4_env["hosp_a_id"]
    staff_headers: dict = phase4_env["staff_a_headers"]
    doc: Doctor = phase4_env["doctors_a"][1]

    # 1. BEFORE_COMMIT rolls back TX1 (zero orphaned appointment/slot), then worker safely recovers
    p1, s1 = _create_fresh_patient_and_slot(client, factory, hosp_id, staff_headers, doc)
    k1 = f"p4-bc-{uuid.uuid4().hex}"
    body1 = {
        "hospital_id": str(hosp_id),
        "patient_id": str(p1),
        "department_id": str(doc.department_id),
        "doctor_id": str(doc.id),
        "slot_id": str(s1),
    }
    resp1 = client.post(
        "/api/v1/appointments",
        headers={**staff_headers, "Idempotency-Key": k1, "X-CareLoop-Fault": "BEFORE_COMMIT"},
        json=body1,
    )
    assert resp1.status_code == 503

    with factory() as s:
        slot_row = s.get(AppointmentSlot, s1)
        assert slot_row is not None and slot_row.status == "AVAILABLE"
        appts = s.execute(select(Appointment).where(Appointment.slot_id == s1)).scalars().all()
        assert len(appts) == 0

    worker = RecoveryWorker(factory, worker_id="test-worker-bc")
    worker.run_once(abandoned_threshold_seconds=0)

    r1_replay = client.post(
        "/api/v1/appointments",
        headers={**staff_headers, "Idempotency-Key": k1},
        json=body1,
    )
    assert r1_replay.status_code == 200
    assert r1_replay.json()["appointment"]["status"] == "CONFIRMED"

    # 2. AFTER_COMMIT_BEFORE_READBACK + TEMP_DB_FAILURE during TX1:
    # Case A: TX1 committed, TX2 skipped -> worker reconciles without duplicate booking
    p2, s2 = _create_fresh_patient_and_slot(client, factory, hosp_id, staff_headers, doc)
    k2 = f"p4-acbr-{uuid.uuid4().hex}"
    body2 = {
        "hospital_id": str(hosp_id),
        "patient_id": str(p2),
        "department_id": str(doc.department_id),
        "doctor_id": str(doc.id),
        "slot_id": str(s2),
    }
    resp2 = client.post(
        "/api/v1/appointments",
        headers={
            **staff_headers,
            "Idempotency-Key": k2,
            "X-CareLoop-Fault": "AFTER_COMMIT_BEFORE_READBACK",
        },
        json=body2,
    )
    assert resp2.status_code == 503
    task_id = resp2.json()["error"]["details"]["recovery_task_id"]

    # Manual retry via protected API reconciles the committed appointment
    retry_resp = client.post(f"/api/v1/recovery/tasks/{task_id}/retry", headers=staff_headers)
    assert retry_resp.status_code == 200
    assert retry_resp.json()["reconciliation_outcome"] == "VERIFIED_COMMITTED"
    assert retry_resp.json()["action_execution_status"] == "VERIFIED_COMMITTED"

    with factory() as s:
        appts2 = s.execute(select(Appointment).where(Appointment.slot_id == s2)).scalars().all()
        assert len(appts2) == 1

    # 3. TEMP_DB_FAILURE during TX1
    p3, s3 = _create_fresh_patient_and_slot(client, factory, hosp_id, staff_headers, doc)
    k3 = f"p4-dbfail-{uuid.uuid4().hex}"
    resp3 = client.post(
        "/api/v1/appointments",
        headers={**staff_headers, "Idempotency-Key": k3, "X-CareLoop-Fault": "TEMP_DB_FAILURE"},
        json={
            "hospital_id": str(hosp_id),
            "patient_id": str(p3),
            "department_id": str(doc.department_id),
            "doctor_id": str(doc.id),
            "slot_id": str(s3),
        },
    )
    assert resp3.status_code == 503
    worker.run_once(abandoned_threshold_seconds=0)
    with factory() as s:
        appts3 = s.execute(select(Appointment).where(Appointment.slot_id == s3)).scalars().all()
        assert len(appts3) == 1


def test_abandoned_action_discovery_duplicate_prevention_and_concurrent_workers(
    phase4_env: dict,
) -> None:
    client: TestClient = phase4_env["client"]
    factory: sessionmaker[Session] = phase4_env["factory"]
    hosp_id: uuid.UUID = phase4_env["hosp_a_id"]
    staff_headers: dict = phase4_env["staff_a_headers"]
    doc: Doctor = phase4_env["doctors_a"][2]

    # Simulate process crash leaving an abandoned IN_PROGRESS ActionIntent with NO RecoveryTask
    p1, s1 = _create_fresh_patient_and_slot(client, factory, hosp_id, staff_headers, doc)
    planned_appt_id = uuid.uuid4()
    abandoned_key = f"p4-aband-{uuid.uuid4().hex}"
    with factory() as s:
        with managed_transaction(s):
            j = PatientJourney(
                hospital_id=hosp_id,
                patient_id=p1,
                channel="DESK",
                current_state="COMMIT_PENDING",
                intent_type="BOOK_APPOINTMENT",
            )
            s.add(j)
            s.flush()
            intent = ActionIntent(
                hospital_id=hosp_id,
                journey_id=j.id,
                patient_id=p1,
                action_type="BOOK_APPOINTMENT",
                idempotency_key=abandoned_key,
                request_fingerprint=f"sha256:{uuid.uuid4().hex}",
                execution_status="IN_PROGRESS",
                payload={
                    "logical_state": "IN_PROGRESS",
                    "department_id": str(doc.department_id),
                    "doctor_id": str(doc.id),
                    "slot_id": str(s1),
                    "planned_appointment_id": str(planned_appt_id),
                    "planned_booking_reference": f"CL-{uuid.uuid4().hex[:8].upper()}",
                    "attempt_count": 1,
                    "recovery": {"attempt_history": []},
                },
            )
            s.add(intent)

    # Duplicate recovery task prevention across repeated discovery calls
    service = RecoveryService()
    d1 = service.discover_abandoned_actions(factory, abandoned_threshold_seconds=0)
    d2 = service.discover_abandoned_actions(factory, abandoned_threshold_seconds=0)
    assert d1 >= 1
    assert d2 == 0
    with factory() as s:
        tasks = s.execute(
            select(RecoveryTask).where(RecoveryTask.idempotency_key == abandoned_key)
        ).scalars().all()
        assert len(tasks) == 1

    # Concurrent recovery workers racing on the same pending tasks via SKIP LOCKED
    # Create 2 more pending tasks so multiple workers contend
    extra_keys = []
    for _ in range(2):
        px, sx = _create_fresh_patient_and_slot(client, factory, hosp_id, staff_headers, doc)
        kx = f"p4-concw-{uuid.uuid4().hex}"
        extra_keys.append((kx, sx))
        r = client.post(
            "/api/v1/appointments",
            headers={**staff_headers, "Idempotency-Key": kx, "X-CareLoop-Fault": "BEFORE_COMMIT"},
            json={
                "hospital_id": str(hosp_id),
                "patient_id": str(px),
                "department_id": str(doc.department_id),
                "doctor_id": str(doc.id),
                "slot_id": str(sx),
            },
        )
        assert r.status_code == 503

    def _run_worker(wid: int) -> dict:
        w = RecoveryWorker(factory, worker_id=f"conc-worker-{wid}")
        return w.run_once(abandoned_threshold_seconds=0)

    with ThreadPoolExecutor(max_workers=3) as pool:
        worker_results = list(pool.map(_run_worker, range(3)))

    total_claimed = sum(r["claimed"] for r in worker_results)
    assert total_claimed >= 3

    with factory() as s:
        assert (
            len(
                s.execute(select(Appointment).where(Appointment.slot_id == s1))
                .scalars()
                .all()
            )
            == 1
        )
        for _kx, sx in extra_keys:
            assert (
                len(
                    s.execute(select(Appointment).where(Appointment.slot_id == sx))
                    .scalars()
                    .all()
                )
                == 1
            )


def test_lease_expiration_stale_worker_fencing_backoff_and_escalation(
    phase4_env: dict,
) -> None:
    client: TestClient = phase4_env["client"]
    factory: sessionmaker[Session] = phase4_env["factory"]
    hosp_id: uuid.UUID = phase4_env["hosp_a_id"]
    staff_headers: dict = phase4_env["staff_a_headers"]
    doc: Doctor = phase4_env["doctors_a"][3]

    # 1. Lease expiration + stale worker protection
    p1, s1 = _create_fresh_patient_and_slot(client, factory, hosp_id, staff_headers, doc)
    k1 = f"p4-lease-{uuid.uuid4().hex}"
    r1 = client.post(
        "/api/v1/appointments",
        headers={
            **staff_headers,
            "Idempotency-Key": k1,
            "X-CareLoop-Fault": "AFTER_COMMIT_BEFORE_READBACK",
        },
        json={
            "hospital_id": str(hosp_id),
            "patient_id": str(p1),
            "department_id": str(doc.department_id),
            "doctor_id": str(doc.id),
            "slot_id": str(s1),
        },
    )
    assert r1.status_code == 503

    service = RecoveryService()
    # Worker 1 claims with 1-second lease and stalls via WORKER_LEASE_EXPIRATION
    claims_w1 = service.claim_due_tasks(factory, worker_id="stale-worker-1", lease_seconds=1)
    target_claim_w1 = next(c for c in claims_w1 if c.idempotency_key == k1)
    with active_fault_scope(frozenset({"WORKER_LEASE_EXPIRATION"})):
        out_w1, _, _ = service.process_claimed_task(factory, claim=target_claim_w1)
    assert out_w1 == "LEASE_STALLED"

    # Wait 1.2s for lease to expire, then Worker 2 reclaims and reconciles
    time.sleep(1.2)
    claims_w2 = service.claim_due_tasks(factory, worker_id="healthy-worker-2", lease_seconds=30)
    target_claim_w2 = next(c for c in claims_w2 if c.idempotency_key == k1)
    assert target_claim_w2.was_expired_lease is True
    out_w2, eid_w2, _ = service.process_claimed_task(factory, claim=target_claim_w2)
    assert out_w2 == "VERIFIED_COMMITTED"
    assert eid_w2 is not None

    # Stale Worker 1 wakes up and tries to overwrite with its expired fencing attempt -> REJECTED!
    stale_out, _ = service._schedule_retry_or_escalate(
        factory,
        claim=target_claim_w1,
        failure_category="PROCESS_CRASH",
        reason_code="LATE_STALE_WRITE",
        detail="Stale worker wake-up",
    )
    assert stale_out == "STALE_WORKER_REJECTED"
    with factory() as s:
        t_final = s.execute(
            select(RecoveryTask).where(RecoveryTask.idempotency_key == k1)
        ).scalar_one()
        assert t_final.resolution_status == "RECONCILED"

    # 2. Bounded exponential backoff calculation check
    rng = random.Random(42)
    d1 = compute_backoff_seconds(1, base_seconds=2.0, max_seconds=10.0, rng=rng)
    d2 = compute_backoff_seconds(2, base_seconds=2.0, max_seconds=10.0, rng=rng)
    d5 = compute_backoff_seconds(5, base_seconds=2.0, max_seconds=10.0, rng=rng)
    assert 2.0 <= d1 <= 2.5
    assert 4.0 <= d2 <= 5.0
    assert d5 <= 10.0

    # 3. Retry limit enforcement & accountable staff handoff escalation
    p2, s2 = _create_fresh_patient_and_slot(client, factory, hosp_id, staff_headers, doc)
    k2 = f"p4-esc-{uuid.uuid4().hex}"
    r2 = client.post(
        "/api/v1/appointments",
        headers={**staff_headers, "Idempotency-Key": k2, "X-CareLoop-Fault": "BEFORE_COMMIT"},
        json={
            "hospital_id": str(hosp_id),
            "patient_id": str(p2),
            "department_id": str(doc.department_id),
            "doctor_id": str(doc.id),
            "slot_id": str(s2),
        },
    )
    assert r2.status_code == 503
    task_id_esc = uuid.UUID(r2.json()["error"]["details"]["recovery_task_id"])
    action_id_esc = r2.json()["error"]["details"]["action_intent_id"]

    # Set max_retries=2 and fast backoff settings; fail attempt 1 transiently, escalate on attempt 2
    with factory() as s:
        with managed_transaction(s):
            t_row = s.get(RecoveryTask, task_id_esc)
            assert t_row is not None
            t_row.max_retries = 2

    fast_settings = Settings(
        _env_file=None,
        app_env="test",
        recovery_base_backoff_seconds=0.1,
        recovery_max_backoff_seconds=1.0,
    )
    c1 = next(
        c
        for c in service.claim_due_tasks(factory, worker_id="esc-w1")
        if c.task_id == task_id_esc
    )
    with active_fault_scope(frozenset({"TEMP_DB_FAILURE"})):
        out1, _, _ = service.process_claimed_task(
            factory, claim=c1, settings=fast_settings
        )
    assert out1 == "FAILED_RETRYABLE"

    time.sleep(1.1)
    c2 = next(
        c
        for c in service.claim_due_tasks(factory, worker_id="esc-w2")
        if c.task_id == task_id_esc
    )
    with active_fault_scope(frozenset({"TEMP_DB_FAILURE"})):
        out2, _, handoff_summary = service.process_claimed_task(
            factory, claim=c2, settings=fast_settings
        )
    assert out2 == "ESCALATED_TO_HANDOFF"
    assert handoff_summary is not None
    assert handoff_summary.assigned_staff_id is not None
    assert handoff_summary.acknowledged_at is None  # Never auto-acknowledged

    # Calling manual retry after escalation fails with 409 RECOVERY_STATE_INVALID
    retry_after = client.post(
        f"/api/v1/recovery/tasks/{task_id_esc}/retry", headers=staff_headers
    )
    assert retry_after.status_code == 409
    assert retry_after.json()["error"]["code"] == "RECOVERY_STATE_INVALID"

    # Check action inspection shows ESCALATED + handoff
    act_esc = client.get(f"/api/v1/actions/{action_id_esc}", headers=staff_headers)
    assert act_esc.status_code == 200
    assert act_esc.json()["logical_state"] == "ESCALATED"
    assert act_esc.json()["handoff_task"]["id"] == str(handoff_summary.id)


def test_historical_reconciliation_reschedule_and_cancellation_recovery(
    phase4_env: dict,
) -> None:
    client: TestClient = phase4_env["client"]
    factory: sessionmaker[Session] = phase4_env["factory"]
    hosp_id: uuid.UUID = phase4_env["hosp_a_id"]
    staff_headers: dict = phase4_env["staff_a_headers"]
    doc: Doctor = phase4_env["doctors_a"][4]

    p1, s1 = _create_fresh_patient_and_slot(client, factory, hosp_id, staff_headers, doc)
    _, s2 = _create_fresh_patient_and_slot(client, factory, hosp_id, staff_headers, doc)
    _, s3 = _create_fresh_patient_and_slot(client, factory, hosp_id, staff_headers, doc)

    # 1. Book s1 with AFTER_COMMIT_BEFORE_READBACK -> recovers, then reschedules to s2,
    #    then we verify re-running reconciliation on original book intent handles historical status!
    k_book = f"p4-hist-b-{uuid.uuid4().hex}"
    r_book = client.post(
        "/api/v1/appointments",
        headers={
            **staff_headers,
            "Idempotency-Key": k_book,
            "X-CareLoop-Fault": "AFTER_COMMIT_BEFORE_READBACK",
        },
        json={
            "hospital_id": str(hosp_id),
            "patient_id": str(p1),
            "department_id": str(doc.department_id),
            "doctor_id": str(doc.id),
            "slot_id": str(s1),
        },
    )
    assert r_book.status_code == 503
    book_action_id = uuid.UUID(r_book.json()["error"]["details"]["action_intent_id"])

    # Recover booking first
    worker = RecoveryWorker(factory, worker_id="hist-worker")
    worker.run_once(abandoned_threshold_seconds=0)

    # Fetch booked appointment ID
    act_data = client.get(f"/api/v1/actions/{book_action_id}", headers=staff_headers).json()
    appt1_id = act_data["result_entity_id"]

    # Now reschedule appt1 -> s2 with AFTER_COMMIT_BEFORE_READBACK
    k_resched = f"p4-hist-r-{uuid.uuid4().hex}"
    r_resched = client.post(
        f"/api/v1/appointments/{appt1_id}/reschedule",
        headers={
            **staff_headers,
            "Idempotency-Key": k_resched,
            "X-CareLoop-Fault": "AFTER_COMMIT_BEFORE_READBACK",
        },
        json={"new_slot_id": str(s2)},
    )
    assert r_resched.status_code == 503
    worker.run_once(abandoned_threshold_seconds=0)

    # Now simulate historical re-check of the ORIGINAL booking intent even though appt1 is RESCHEDULED and s1 is AVAILABLE
    with factory() as s:
        with managed_transaction(s):
            orig_intent = s.get(ActionIntent, book_action_id)
            orig_task = s.execute(
                select(RecoveryTask).where(RecoveryTask.idempotency_key == k_book)
            ).scalar_one()
            assert orig_intent is not None
            orig_intent.execution_status = "COMMIT_UNKNOWN"
            orig_task.resolution_status = "PENDING"
            orig_task.next_retry_at = utc_now()
    worker.run_once(abandoned_threshold_seconds=0)
    with factory() as s:
        orig_intent_after = s.get(ActionIntent, book_action_id)
        s1_after = s.get(AppointmentSlot, s1)
        assert orig_intent_after is not None and orig_intent_after.execution_status == "VERIFIED_COMMITTED"
        # s1 was NOT erroneously re-booked!
        assert s1_after is not None and s1_after.status == "AVAILABLE"

    # 2. Uncertain rescheduling where new_slot gets claimed before recovery -> preserves confirmed appt
    resched_act_id = uuid.UUID(r_resched.json()["error"]["details"]["action_intent_id"])
    appt2_id = client.get(
        f"/api/v1/actions/{resched_act_id}", headers=staff_headers
    ).json()["result_entity_id"]
    k_resched_fail = f"p4-rfail-{uuid.uuid4().hex}"
    r_rf = client.post(
        f"/api/v1/appointments/{appt2_id}/reschedule",
        headers={
            **staff_headers,
            "Idempotency-Key": k_resched_fail,
            "X-CareLoop-Fault": "BEFORE_COMMIT",
        },
        json={"new_slot_id": str(s3)},
    )
    assert r_rf.status_code == 503
    # Someone else blocks s3 before worker runs
    with factory() as s:
        with managed_transaction(s):
            s3_row = s.get(AppointmentSlot, s3)
            assert s3_row is not None
            s3_row.status = "BLOCKED"

    worker.run_once(abandoned_threshold_seconds=0)
    # Original appt2 MUST remain CONFIRMED and s2 MUST remain BOOKED!
    appt2_check = client.get(f"/api/v1/appointments/{appt2_id}", headers=staff_headers)
    assert appt2_check.status_code == 200
    assert appt2_check.json()["status"] == "CONFIRMED"
    assert appt2_check.json()["slot"]["status"] == "BOOKED"

    # 3. Uncertain cancellation reconciliation (BEFORE_COMMIT -> worker completes cancel & releases s2)
    k_cancel = f"p4-can-{uuid.uuid4().hex}"
    r_can = client.post(
        f"/api/v1/appointments/{appt2_id}/cancel",
        headers={
            **staff_headers,
            "Idempotency-Key": k_cancel,
            "X-CareLoop-Fault": "BEFORE_COMMIT",
        },
        json={"cancellation_reason": "Uncertain cancel recovery"},
    )
    assert r_can.status_code == 503
    worker.run_once(abandoned_threshold_seconds=0)
    appt2_after_cancel = client.get(
        f"/api/v1/appointments/{appt2_id}", headers=staff_headers
    )
    assert appt2_after_cancel.status_code == 200
    assert appt2_after_cancel.json()["status"] == "CANCELLED"
    assert appt2_after_cancel.json()["slot"]["status"] == "AVAILABLE"


def test_recovery_api_authorization_tenant_isolation_and_fault_disabled_in_prod(
    phase4_env: dict,
) -> None:
    client: TestClient = phase4_env["client"]
    factory: sessionmaker[Session] = phase4_env["factory"]
    hosp_id: uuid.UUID = phase4_env["hosp_a_id"]
    staff_headers: dict = phase4_env["staff_a_headers"]
    doc: Doctor = phase4_env["doctors_a"][5]

    # Create an action & recovery task for patient_a0
    patient_a0 = phase4_env["patients_a"][0]
    slot_start = datetime.now(_IST) + timedelta(days=12, hours=2)
    with factory() as s:
        with managed_transaction(s):
            slot = AppointmentSlot(
                hospital_id=hosp_id,
                department_id=doc.department_id,
                doctor_id=doc.id,
                slot_start=slot_start,
                slot_end=slot_start + timedelta(minutes=20),
                status="AVAILABLE",
            )
            s.add(slot)
            s.flush()
            slot_id = slot.id

    r_fault = client.post(
        "/api/v1/appointments",
        headers={
            **staff_headers,
            "Idempotency-Key": f"p4-auth-{uuid.uuid4().hex}",
            "X-CareLoop-Fault": "BEFORE_COMMIT",
        },
        json={
            "hospital_id": str(hosp_id),
            "patient_id": str(patient_a0),
            "department_id": str(doc.department_id),
            "doctor_id": str(doc.id),
            "slot_id": str(slot_id),
        },
    )
    assert r_fault.status_code == 503
    action_id = r_fault.json()["error"]["details"]["action_intent_id"]
    task_id = r_fault.json()["error"]["details"]["recovery_task_id"]

    # Fetch journey_id
    act = client.get(f"/api/v1/actions/{action_id}", headers=staff_headers)
    assert act.status_code == 200
    journey_id = act.json()["journey_id"]

    # Unauthenticated denied (401)
    assert client.get(f"/api/v1/actions/{action_id}").status_code == 401
    assert client.get(f"/api/v1/journeys/{journey_id}").status_code == 401
    assert client.get("/api/v1/recovery/tasks").status_code == 401
    assert client.post(f"/api/v1/recovery/tasks/{task_id}/retry").status_code == 401

    # Patient A0 can inspect their OWN action & journey, but CANNOT access recovery task admin APIs or inject faults
    assert (
        client.get(
            f"/api/v1/actions/{action_id}", headers=phase4_env["patient_a0_headers"]
        ).status_code
        == 200
    )
    assert (
        client.get(
            f"/api/v1/journeys/{journey_id}", headers=phase4_env["patient_a0_headers"]
        ).status_code
        == 200
    )
    assert (
        client.get(
            "/api/v1/recovery/tasks", headers=phase4_env["patient_a0_headers"]
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/recovery/tasks/{task_id}/retry",
            headers=phase4_env["patient_a0_headers"],
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/appointments",
            headers={
                **phase4_env["patient_a0_headers"],
                "Idempotency-Key": f"pat-fault-{uuid.uuid4().hex}",
                "X-CareLoop-Fault": "BEFORE_COMMIT",
            },
            json={
                "hospital_id": str(hosp_id),
                "patient_id": str(patient_a0),
                "department_id": str(doc.department_id),
                "doctor_id": str(doc.id),
                "slot_id": str(slot_id),
            },
        ).status_code
        == 403
    )

    # Patient A1 cannot read Patient A0's action or journey -> 403
    assert (
        client.get(
            f"/api/v1/actions/{action_id}", headers=phase4_env["patient_a1_headers"]
        ).status_code
        == 403
    )
    assert (
        client.get(
            f"/api/v1/journeys/{journey_id}", headers=phase4_env["patient_a1_headers"]
        ).status_code
        == 403
    )

    # Nurse can read recovery task but cannot trigger manual retry -> 403
    assert (
        client.get(
            f"/api/v1/recovery/tasks/{task_id}", headers=phase4_env["nurse_a_headers"]
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/recovery/tasks/{task_id}/retry",
            headers=phase4_env["nurse_a_headers"],
        ).status_code
        == 403
    )

    # Cross-hospital staff B denied -> 403
    assert (
        client.get(
            f"/api/v1/actions/{action_id}", headers=phase4_env["staff_b_headers"]
        ).status_code
        == 403
    )
    assert (
        client.get(
            f"/api/v1/recovery/tasks/{task_id}", headers=phase4_env["staff_b_headers"]
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/recovery/tasks/{task_id}/retry",
            headers=phase4_env["staff_b_headers"],
        ).status_code
        == 403
    )

    # Fault injection disabled outside development/test
    prod_settings = Settings(
        _env_file=None,
        app_env="production",
        fault_injection_enabled=True,
        database_url="postgresql+psycopg://u:p@127.0.0.1:5432/db",
    )
    assert prod_settings.is_fault_injection_active is False

    disabled_settings = Settings(
        _env_file=None,
        app_env="test",
        fault_injection_enabled=False,
        database_url="postgresql+psycopg://u:p@127.0.0.1:5432/db",
    )
    dis_app = create_app()
    dis_app.dependency_overrides[get_settings] = lambda: disabled_settings
    dis_app.dependency_overrides[get_db_session_factory] = lambda: factory
    dis_client = TestClient(dis_app)
    r_dis = dis_client.post(
        "/api/v1/appointments",
        headers={
            **staff_headers,
            "Idempotency-Key": f"dis-fault-{uuid.uuid4().hex}",
            "X-CareLoop-Fault": "BEFORE_COMMIT",
        },
        json={
            "hospital_id": str(hosp_id),
            "patient_id": str(patient_a0),
            "department_id": str(doc.department_id),
            "doctor_id": str(doc.id),
            "slot_id": str(slot_id),
        },
    )
    assert r_dis.status_code == 403
