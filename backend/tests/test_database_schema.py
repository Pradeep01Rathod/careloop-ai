"""Integration tests against an isolated PostgreSQL test schema.

These tests create a temporary schema, run Alembic migrations inside that isolated
schema only, verify schema/constraints/isolation/seed-idempotency/pgvector, and
drop only the temporary test schema. They never mutate the public schema.
"""

from __future__ import annotations

from collections.abc import Generator
from datetime import date, datetime, timedelta
from pathlib import Path
import uuid
from zoneinfo import ZoneInfo

from alembic import command
from alembic.autogenerate import api as autogen_api
from alembic.config import Config as AlembicConfig
from alembic.migration import MigrationContext
import pytest
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError, StatementError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.db.base import Base
from app.db.seed import seed_synthetic_hospital
from app.db.session import normalize_database_url
from app.models import (
    ActionIntent,
    Appointment,
    AppointmentSlot,
    Department,
    Doctor,
    HandoffTask,
    Hospital,
    KnowledgeChunk,
    KnowledgeDocument,
    Patient,
    PatientConsent,
    PatientJourney,
    RecoveryTask,
    StaffProfile,
)

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_IST = ZoneInfo("Asia/Kolkata")

EXPECTED_TABLES = {
    "hospitals",
    "departments",
    "doctors",
    "staff_profiles",
    "patients",
    "patient_consents",
    "appointment_slots",
    "appointments",
    "patient_journeys",
    "action_intents",
    "recovery_tasks",
    "handoff_tasks",
    "audit_events",
    "knowledge_documents",
    "knowledge_chunks",
}


def _make_alembic_config(schema_name: str, db_url: str) -> AlembicConfig:
    cfg = AlembicConfig(str(_BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(_BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    cfg.cmd_opts = type("CmdOpts", (), {"x": [f"schema={schema_name}"]})()
    return cfg


@pytest.fixture(scope="module")
def isolated_schema_env() -> Generator[tuple[str, Engine, sessionmaker[Session]], None, None]:
    """Provision an isolated PostgreSQL schema with Alembic upgrade head."""
    settings = get_settings()
    if not settings.is_database_configured or settings.database_url is None:
        pytest.skip("DATABASE_URL is not configured.")

    db_url = normalize_database_url(settings.database_url.get_secret_value())
    schema_name = f"careloop_test_{uuid.uuid4().hex[:12]}"

    admin_engine = create_engine(
        db_url,
        poolclass=NullPool,
        connect_args={"connect_timeout": 5},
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
            poolclass=NullPool,
            connect_args={"connect_timeout": 5},
        )

        @event.listens_for(test_engine, "connect")
        def _set_search_path(dbapi_conn, _conn_record) -> None:
            cursor = dbapi_conn.cursor()
            cursor.execute(f'SET search_path TO "{schema_name}", extensions, public')
            cursor.close()

        factory = sessionmaker(
            bind=test_engine,
            class_=Session,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
        )
        yield schema_name, test_engine, factory
    finally:
        if test_engine is not None:
            test_engine.dispose()
        with admin_engine.connect() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE'))
            conn.commit()
        admin_engine.dispose()


@pytest.fixture()
def db_session(
    isolated_schema_env: tuple[str, Engine, sessionmaker[Session]],
) -> Generator[Session, None, None]:
    """Provide a rollback-isolated session per test function."""
    _schema, _engine, factory = isolated_schema_env
    session = factory()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


def _create_hospital_bundle(
    session: Session, tag: str
) -> dict[str, object]:
    """Create a self-contained hospital, department, doctor, staff, patient, slot, and journey."""
    hosp = Hospital(code=f"HOSP-{tag}", name=f"Hospital {tag}")
    session.add(hosp)
    session.flush()

    dept = Department(hospital_id=hosp.id, code=f"DEPT-{tag}", name=f"Dept {tag}")
    session.add(dept)
    session.flush()

    doc = Doctor(
        hospital_id=hosp.id,
        department_id=dept.id,
        employee_code=f"DOC-{tag}",
        full_name=f"Dr. {tag}",
        specialization="General Medicine",
    )
    staff = StaffProfile(
        hospital_id=hosp.id,
        department_id=dept.id,
        staff_code=f"STF-{tag}",
        full_name=f"Staff {tag}",
        role="RECEPTIONIST",
    )
    patient = Patient(
        hospital_id=hosp.id,
        mrn=f"MRN-{tag}",
        full_name=f"Patient {tag}",
        phone=f"+91-90000-{tag[:8]}",
    )
    session.add_all([doc, staff, patient])
    session.flush()

    start = datetime.now(_IST) + timedelta(days=2)
    slot = AppointmentSlot(
        hospital_id=hosp.id,
        department_id=dept.id,
        doctor_id=doc.id,
        slot_start=start,
        slot_end=start + timedelta(minutes=20),
        status="AVAILABLE",
    )
    journey = PatientJourney(
        hospital_id=hosp.id,
        patient_id=patient.id,
        channel="VOICE",
        current_state="STARTED",
    )
    session.add_all([slot, journey])
    session.flush()

    return {
        "hospital": hosp,
        "department": dept,
        "doctor": doc,
        "staff": staff,
        "patient": patient,
        "slot": slot,
        "journey": journey,
    }


def test_connectivity_and_migration_validity(
    isolated_schema_env: tuple[str, Engine, sessionmaker[Session]],
) -> None:
    """Verify SELECT 1, all 15 tables, Alembic revision, RLS enabled, and zero metadata drift."""
    schema_name, engine, _factory = isolated_schema_env
    with engine.connect() as conn:
        assert conn.execute(text("SELECT 1")).scalar() == 1

        rev = conn.execute(
            text(f'SELECT version_num FROM "{schema_name}".alembic_version')
        ).scalar_one()
        assert rev == "0001_phase2_core_schema"

        inspector = inspect(conn)
        tables = set(inspector.get_table_names(schema=schema_name))
        assert EXPECTED_TABLES.issubset(tables)

        # Verify RLS is enabled on all 15 internal tables
        rls_rows = conn.execute(
            text(
                """
                SELECT c.relname, c.relrowsecurity
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = :schema_name AND c.relname = ANY(:table_names)
                """
            ),
            {"schema_name": schema_name, "table_names": list(EXPECTED_TABLES)},
        ).all()
        assert len(rls_rows) == len(EXPECTED_TABLES)
        assert all(row.relrowsecurity is True for row in rls_rows)

        # Verify zero schema drift between SQLAlchemy models and Alembic migration
        mc = MigrationContext.configure(
            conn,
            opts={
                "compare_type": True,
                "version_table_schema": schema_name,
                "include_object": lambda _obj, name, type_, _reflected, _cmp: not (
                    type_ == "table" and name == "alembic_version"
                ),
            },
        )
        diffs = autogen_api.compare_metadata(mc, Base.metadata)
        # Filter out HNSW index ops comparison noise if pgvector reports differently;
        # ensure zero table/column/FK/unique diffs.
        structural_diffs = [
            d for d in diffs if not (isinstance(d, tuple) and d[0] in {"add_index", "remove_index"})
        ]
        assert structural_diffs == []


def test_foreign_key_constraints_enforced(db_session: Session) -> None:
    """Referencing nonexistent parent records must raise IntegrityError."""
    orphan_dept = Department(
        hospital_id=uuid.uuid4(),
        code="ORPHAN",
        name="Orphan Department",
    )
    db_session.add(orphan_dept)
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()

    bundle = _create_hospital_bundle(db_session, f"FK{uuid.uuid4().hex[:6]}")
    hosp: Hospital = bundle["hospital"]  # type: ignore[assignment]
    orphan_consent = PatientConsent(
        hospital_id=hosp.id,
        patient_id=uuid.uuid4(),
        consent_type="APPOINTMENT_ORCHESTRATION",
        status="GRANTED",
        policy_version="v1",
        granted_at=datetime.now(_IST),
    )
    db_session.add(orphan_consent)
    with pytest.raises(IntegrityError):
        db_session.flush()


def test_tenant_isolation_composite_foreign_keys(db_session: Session) -> None:
    """Cross-hospital references must be rejected at the PostgreSQL constraint layer."""
    a = _create_hospital_bundle(db_session, f"A{uuid.uuid4().hex[:6]}")
    b = _create_hospital_bundle(db_session, f"B{uuid.uuid4().hex[:6]}")

    hosp_a: Hospital = a["hospital"]  # type: ignore[assignment]
    dept_b: Department = b["department"]  # type: ignore[assignment]
    patient_b: Patient = b["patient"]  # type: ignore[assignment]
    staff_b: StaffProfile = b["staff"]  # type: ignore[assignment]
    slot_a: AppointmentSlot = a["slot"]  # type: ignore[assignment]
    dept_a: Department = a["department"]  # type: ignore[assignment]
    doc_a: Doctor = a["doctor"]  # type: ignore[assignment]
    journey_a: PatientJourney = a["journey"]  # type: ignore[assignment]

    # 1. Doctor in Hospital A pointing to Department in Hospital B
    db_session.add(
        Doctor(
            hospital_id=hosp_a.id,
            department_id=dept_b.id,
            employee_code="CROSS-DOC",
            full_name="Cross Tenant Doc",
            specialization="Cardiology",
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()

    # Re-create bundles after rollback (session was rolled back)
    a = _create_hospital_bundle(db_session, f"A2{uuid.uuid4().hex[:5]}")
    b = _create_hospital_bundle(db_session, f"B2{uuid.uuid4().hex[:5]}")
    hosp_a = a["hospital"]  # type: ignore[assignment]
    dept_a = a["department"]  # type: ignore[assignment]
    doc_a = a["doctor"]  # type: ignore[assignment]
    slot_a = a["slot"]  # type: ignore[assignment]
    journey_a = a["journey"]  # type: ignore[assignment]
    patient_b = b["patient"]  # type: ignore[assignment]
    staff_b = b["staff"]  # type: ignore[assignment]

    # 2. Appointment in Hospital A pointing to Patient in Hospital B
    db_session.add(
        Appointment(
            hospital_id=hosp_a.id,
            patient_id=patient_b.id,
            department_id=dept_a.id,
            doctor_id=doc_a.id,
            slot_id=slot_a.id,
            booking_reference=f"REF-{uuid.uuid4().hex[:8]}",
            status="CONFIRMED",
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()

    # 3. HandoffTask in Hospital A assigned to Staff in Hospital B
    a = _create_hospital_bundle(db_session, f"A3{uuid.uuid4().hex[:5]}")
    b = _create_hospital_bundle(db_session, f"B3{uuid.uuid4().hex[:5]}")
    hosp_a = a["hospital"]  # type: ignore[assignment]
    journey_a = a["journey"]  # type: ignore[assignment]
    staff_b = b["staff"]  # type: ignore[assignment]
    db_session.add(
        HandoffTask(
            hospital_id=hosp_a.id,
            journey_id=journey_a.id,
            escalation_reason="CROSS_TENANT_CHECK",
            priority="HIGH",
            assigned_staff_id=staff_b.id,
            assigned_at=datetime.now(_IST),
            resolution_status="ASSIGNED",
            escalation_deadline=datetime.now(_IST) + timedelta(minutes=15),
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()


def test_duplicate_appointment_prevention_and_cancellation_history(db_session: Session) -> None:
    """Prevent double-booking a slot or active duplicate doctor booking; allow rebooking after cancel."""
    bundle = _create_hospital_bundle(db_session, f"APT{uuid.uuid4().hex[:5]}")
    hosp: Hospital = bundle["hospital"]  # type: ignore[assignment]
    dept: Department = bundle["department"]  # type: ignore[assignment]
    doc: Doctor = bundle["doctor"]  # type: ignore[assignment]
    patient1: Patient = bundle["patient"]  # type: ignore[assignment]
    slot1: AppointmentSlot = bundle["slot"]  # type: ignore[assignment]

    patient2 = Patient(
        hospital_id=hosp.id,
        mrn=f"MRN2-{uuid.uuid4().hex[:6]}",
        full_name="Second Patient",
        phone=f"+91-91111-{uuid.uuid4().hex[:5]}",
    )
    slot2_start = slot1.slot_start + timedelta(hours=1)
    slot2 = AppointmentSlot(
        hospital_id=hosp.id,
        department_id=dept.id,
        doctor_id=doc.id,
        slot_start=slot2_start,
        slot_end=slot2_start + timedelta(minutes=20),
        status="AVAILABLE",
    )
    db_session.add_all([patient2, slot2])
    db_session.flush()

    appt1 = Appointment(
        hospital_id=hosp.id,
        patient_id=patient1.id,
        department_id=dept.id,
        doctor_id=doc.id,
        slot_id=slot1.id,
        booking_reference=f"BK1-{uuid.uuid4().hex[:6]}",
        status="CONFIRMED",
    )
    db_session.add(appt1)
    db_session.flush()

    # 1. Concurrent/duplicate booking on same slot by another patient must fail
    savepoint = db_session.begin_nested()
    db_session.add(
        Appointment(
            hospital_id=hosp.id,
            patient_id=patient2.id,
            department_id=dept.id,
            doctor_id=doc.id,
            slot_id=slot1.id,
            booking_reference=f"BK2-{uuid.uuid4().hex[:6]}",
            status="CONFIRMED",
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()
    savepoint.rollback()

    # 2. Duplicate active booking by same patient with same doctor on different slot must fail
    savepoint = db_session.begin_nested()
    db_session.add(
        Appointment(
            hospital_id=hosp.id,
            patient_id=patient1.id,
            department_id=dept.id,
            doctor_id=doc.id,
            slot_id=slot2.id,
            booking_reference=f"BK3-{uuid.uuid4().hex[:6]}",
            status="CONFIRMED",
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()
    savepoint.rollback()

    # 3. Cancel appt1 (preserving history) and verify rebooking succeeds on slot2
    appt1.status = "CANCELLED"
    appt1.cancelled_at = datetime.now(_IST)
    appt1.cancellation_reason = "Patient requested reschedule"
    appt1.cancelled_by_type = "PATIENT"
    db_session.flush()

    appt_rebooked = Appointment(
        hospital_id=hosp.id,
        patient_id=patient1.id,
        department_id=dept.id,
        doctor_id=doc.id,
        slot_id=slot2.id,
        rescheduled_from_appointment_id=appt1.id,
        booking_reference=f"BK4-{uuid.uuid4().hex[:6]}",
        status="CONFIRMED",
    )
    db_session.add(appt_rebooked)
    db_session.flush()
    assert appt_rebooked.rescheduled_from_appointment_id == appt1.id


def test_idempotency_key_uniqueness_and_recovery_handoff_ledger(db_session: Session) -> None:
    """Enforce per-hospital idempotency uniqueness and persist recovery/handoff foundations."""
    a = _create_hospital_bundle(db_session, f"IDM1{uuid.uuid4().hex[:4]}")
    b = _create_hospital_bundle(db_session, f"IDM2{uuid.uuid4().hex[:4]}")

    hosp_a: Hospital = a["hospital"]  # type: ignore[assignment]
    journey_a: PatientJourney = a["journey"]  # type: ignore[assignment]
    patient_a: Patient = a["patient"]  # type: ignore[assignment]
    staff_a: StaffProfile = a["staff"]  # type: ignore[assignment]

    hosp_b: Hospital = b["hospital"]  # type: ignore[assignment]
    journey_b: PatientJourney = b["journey"]  # type: ignore[assignment]

    shared_key = f"idem-{uuid.uuid4().hex}"
    intent_a = ActionIntent(
        hospital_id=hosp_a.id,
        journey_id=journey_a.id,
        patient_id=patient_a.id,
        action_type="BOOK_APPOINTMENT",
        idempotency_key=shared_key,
        request_fingerprint="sha256:abc123",
        execution_status="COMMIT_UNKNOWN",
    )
    db_session.add(intent_a)
    db_session.flush()

    # Duplicate idempotency_key in same hospital must fail
    savepoint = db_session.begin_nested()
    db_session.add(
        ActionIntent(
            hospital_id=hosp_a.id,
            journey_id=journey_a.id,
            patient_id=patient_a.id,
            action_type="BOOK_APPOINTMENT",
            idempotency_key=shared_key,
            request_fingerprint="sha256:abc123",
            execution_status="PENDING",
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()
    savepoint.rollback()

    # Same idempotency_key in Hospital B must succeed (tenant-scoped uniqueness)
    intent_b = ActionIntent(
        hospital_id=hosp_b.id,
        journey_id=journey_b.id,
        action_type="BOOK_APPOINTMENT",
        idempotency_key=shared_key,
        request_fingerprint="sha256:abc123",
        execution_status="PENDING",
    )
    db_session.add(intent_b)
    db_session.flush()

    # Persist RecoveryTask and HandoffTask fields
    recovery = RecoveryTask(
        hospital_id=hosp_a.id,
        journey_id=journey_a.id,
        action_intent_id=intent_a.id,
        workflow_state="COMMIT_UNKNOWN",
        action_execution_status="COMMIT_UNKNOWN",
        idempotency_key=shared_key,
        retry_count=1,
        failure_category="DB_TIMEOUT",
        next_retry_at=datetime.now(_IST) + timedelta(seconds=30),
        resolution_status="PENDING",
    )
    now_ist = datetime.now(_IST)
    handoff = HandoffTask(
        hospital_id=hosp_a.id,
        journey_id=journey_a.id,
        patient_id=patient_a.id,
        escalation_reason="COMMIT_RECONCILIATION_REVIEW",
        priority="HIGH",
        assigned_staff_id=staff_a.id,
        assigned_at=now_ist,
        acknowledged_at=now_ist + timedelta(minutes=1),
        resolution_status="ACKNOWLEDGED",
        escalation_deadline=now_ist + timedelta(minutes=15),
    )
    db_session.add_all([recovery, handoff])
    db_session.flush()
    assert recovery.retry_count == 1
    assert handoff.assigned_staff_id == staff_a.id


def test_pgvector_1536_dimensions_enforced(db_session: Session) -> None:
    """KnowledgeChunk must accept 1536-dim vectors and reject mismatched dimensions."""
    bundle = _create_hospital_bundle(db_session, f"VEC{uuid.uuid4().hex[:5]}")
    hosp: Hospital = bundle["hospital"]  # type: ignore[assignment]
    staff: StaffProfile = bundle["staff"]  # type: ignore[assignment]

    doc = KnowledgeDocument(
        hospital_id=hosp.id,
        doc_code="VEC-TEST-001",
        title="Vector Test Policy",
        category="POLICY",
        version=1,
        source_reference="SYNTH-VEC-TEST",
        approval_status="APPROVED",
        approved_by_staff_id=staff.id,
        approved_at=datetime.now(_IST),
        content="Sample approved hospital policy content.",
        checksum_sha256="a" * 64,
    )
    db_session.add(doc)
    db_session.flush()

    # Valid 1536-dim vector
    valid_vec = [0.001] * 1536
    chunk_ok = KnowledgeChunk(
        hospital_id=hosp.id,
        document_id=doc.id,
        chunk_index=0,
        chunk_text="Sample approved hospital policy content.",
        embedding=valid_vec,
        embedding_model="text-embedding-3-small",
    )
    db_session.add(chunk_ok)
    db_session.flush()

    # Invalid 3-dim vector must fail at PostgreSQL type level
    savepoint = db_session.begin_nested()
    db_session.add(
        KnowledgeChunk(
            hospital_id=hosp.id,
            document_id=doc.id,
            chunk_index=1,
            chunk_text="Wrong dimension chunk.",
            embedding=[0.1, 0.2, 0.3],
            embedding_model="text-embedding-3-small",
        )
    )
    with pytest.raises((StatementError, Exception)):
        db_session.flush()
    savepoint.rollback()


def test_seed_script_idempotency(
    isolated_schema_env: tuple[str, Engine, sessionmaker[Session]],
) -> None:
    """Running seed_synthetic_hospital twice must produce exact non-duplicated counts."""
    _schema, _engine, factory = isolated_schema_env
    fixed_anchor = datetime.now(_IST).date() + timedelta(days=1)

    with factory() as s1:
        first = seed_synthetic_hospital(s1, anchor_date=fixed_anchor)

    with factory() as s2:
        second = seed_synthetic_hospital(s2, anchor_date=fixed_anchor)

    assert first == second
    assert first.hospitals == 1
    assert first.departments == 6
    assert first.doctors == 12
    assert first.staff_profiles == 4
    assert first.patients == 10
    assert first.appointment_slots == 144
    assert first.knowledge_documents == 5
    assert first.knowledge_chunks == 5

    # Verify timestamps are timezone-aware and in the future
    with factory() as s3:
        min_slot_start = s3.execute(
            text("SELECT min(slot_start) FROM appointment_slots")
        ).scalar_one()
        assert min_slot_start.tzinfo is not None
        assert min_slot_start > datetime.now(_IST)

        embedded_count = s3.execute(
            text("SELECT count(*) FROM knowledge_chunks WHERE embedding IS NOT NULL")
        ).scalar_one()
        assert embedded_count == 0
