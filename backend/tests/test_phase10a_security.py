"""Phase 10B targeted security, Supabase JWT, NOBYPASSRLS, RecoveryWorker & rollback tests."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
import time
import uuid
from zoneinfo import ZoneInfo

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import jwt
import pytest
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.core.auth import create_synthetic_demo_token
from app.core.config import Settings, get_settings
from app.db.base import utc_now
from app.db.seed import HOSPITAL_CODE, seed_synthetic_hospital
from app.db.session import (
    attach_rls_pool_listeners,
    clear_active_tenant_context,
    get_active_tenant_context,
    get_db_session_factory,
    managed_transaction,
    normalize_database_url,
    set_active_tenant_context,
)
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
    KnowledgeChunk,
    KnowledgeDocument,
    Patient,
    PatientConsent,
    PatientJourney,
    RecoveryTask,
    StaffProfile,
)
from app.workers.recovery_worker import RecoveryWorker

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_REPO_ROOT = _BACKEND_DIR.parent
_IST = ZoneInfo("Asia/Kolkata")
_TEST_JWT_SECRET = "careloop-p10b-unit-test-jwt-secret-32chars-min"


def _adapt_sql_to_isolated_env(
    raw_sql: str,
    *,
    schema_name: str,
    app_role: str,
    worker_role: str,
) -> str:
    return (
        raw_sql.replace("careloop_app", app_role)
        .replace("careloop_worker", worker_role)
        .replace("public.", f"{schema_name}.")
        .replace("pg_catalog, public, pg_temp", f"pg_catalog, {schema_name}, pg_temp")
        .replace("ON SCHEMA public", f"ON SCHEMA {schema_name}")
        .replace("SCHEMA public FROM", f"SCHEMA {schema_name} FROM")
        .replace("nspname = 'public'", f"nspname = '{schema_name}'")
        .replace("table_schema = 'public'", f"table_schema = '{schema_name}'")
        .replace("schemaname = 'public'", f"schemaname = '{schema_name}'")
    )


def _make_rls_engine(
    db_url: str, *, username: str, password: str, schema_name: str
):
    from sqlalchemy.engine import make_url

    parsed_u = make_url(db_url)
    base_user = parsed_u.username or "postgres"
    pooler_suffix = f".{base_user.split('.', 1)[1]}" if "." in base_user else ""
    role_url = parsed_u.set(username=f"{username}{pooler_suffix}", password=password)
    eng = create_engine(
        role_url,
        pool_size=2,
        max_overflow=0,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 10},
    )

    @event.listens_for(eng, "connect")
    def _set_path(dbapi_conn, _rec) -> None:
        cur = dbapi_conn.cursor()
        cur.execute(f'SET search_path TO "{schema_name}", extensions, public')
        cur.close()
        dbapi_conn.commit()

    return attach_rls_pool_listeners(eng)


@pytest.fixture(scope="module")
def phase10a_env():
    settings = get_settings()
    if not settings.is_database_configured or settings.database_url is None:
        pytest.skip("DATABASE_URL not configured")

    db_url = normalize_database_url(settings.database_url.get_secret_value())
    suffix = uuid.uuid4().hex[:8]
    schema_name = f"careloop_test_p10b_{suffix}"
    rls_role = f"careloop_test_app_{suffix}"
    worker_role = f"careloop_test_wrk_{suffix}"
    rls_pass = f"ClApp_{uuid.uuid4().hex[:18]}!"
    worker_pass = f"ClWrk_{uuid.uuid4().hex[:18]}!"

    admin_engine = create_engine(
        db_url, poolclass=NullPool, connect_args={"connect_timeout": 10}
    )
    with admin_engine.connect() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema_name}"'))
        conn.commit()

    alembic_cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(_BACKEND_DIR / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    alembic_cfg.cmd_opts = type("CmdOpts", (), {"x": [f"schema={schema_name}"]})()

    iso_engine = None
    rls_engine = None
    worker_engine = None
    try:
        command.upgrade(alembic_cfg, "head")

        iso_engine = create_engine(
            db_url,
            pool_size=2,
            max_overflow=1,
            pool_pre_ping=True,
            connect_args={"connect_timeout": 10},
        )

        @event.listens_for(iso_engine, "connect")
        def _set_path_admin(dbapi_conn, _rec) -> None:
            cur = dbapi_conn.cursor()
            cur.execute(f'SET search_path TO "{schema_name}", extensions, public')
            cur.close()
            dbapi_conn.commit()

        attach_rls_pool_listeners(iso_engine)
        admin_factory = sessionmaker(
            bind=iso_engine,
            class_=Session,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
        )

        with admin_factory() as s:
            seed_synthetic_hospital(s)
            hosp_a = s.execute(
                select(Hospital).where(Hospital.code == HOSPITAL_CODE)
            ).scalar_one()
            coord_a = s.execute(
                select(StaffProfile).where(
                    StaffProfile.hospital_id == hosp_a.id,
                    StaffProfile.staff_code == "STF-SYN-002",
                )
            ).scalar_one()
            nurse_a = s.execute(
                select(StaffProfile).where(
                    StaffProfile.hospital_id == hosp_a.id,
                    StaffProfile.staff_code == "STF-SYN-003",
                )
            ).scalar_one()
            pat_a0 = s.execute(
                select(Patient).where(
                    Patient.hospital_id == hosp_a.id, Patient.mrn == "MRN-SYN-1001"
                )
            ).scalar_one()
            pat_a1 = s.execute(
                select(Patient).where(
                    Patient.hospital_id == hosp_a.id, Patient.mrn == "MRN-SYN-1002"
                )
            ).scalar_one()
            cardio = s.execute(
                select(Department).where(
                    Department.hospital_id == hosp_a.id, Department.code == "CARDIO"
                )
            ).scalar_one()
            doc_a = s.execute(
                select(Doctor).where(
                    Doctor.hospital_id == hosp_a.id, Doctor.department_id == cardio.id
                )
            ).scalars().first()
            assert doc_a is not None
            slots_a = s.execute(
                select(AppointmentSlot)
                .where(
                    AppointmentSlot.hospital_id == hosp_a.id,
                    AppointmentSlot.doctor_id == doc_a.id,
                    AppointmentSlot.status == "AVAILABLE",
                )
                .order_by(AppointmentSlot.slot_start.asc())
            ).scalars().all()
            assert len(slots_a) >= 6

            # Book slots_a[4] for pat_a1 and block slots_a[5] to verify slot ownership protection
            slot_a1_booked = slots_a[4]
            slot_blocked = slots_a[5]
            slot_a1_booked.status = "BOOKED"
            slot_blocked.status = "BLOCKED"
            appt_a1_booked = Appointment(
                hospital_id=hosp_a.id,
                patient_id=pat_a1.id,
                department_id=cardio.id,
                doctor_id=doc_a.id,
                slot_id=slot_a1_booked.id,
                booking_reference=f"CL-A1-{suffix[:6].upper()}",
                status="CONFIRMED",
            )
            s.add(appt_a1_booked)

            # Add one DRAFT knowledge doc + chunk in Hospital A to verify draft isolation from patients
            draft_doc = KnowledgeDocument(
                hospital_id=hosp_a.id,
                doc_code="DRAFT-SYN-999",
                title="Internal Unapproved Draft SOP",
                category="POLICY",
                version=1,
                source_reference="DRAFT-INTERNAL-v1",
                approval_status="DRAFT",
                content="Internal draft content not approved for patients.",
                checksum_sha256="d" * 64,
                is_active=True,
            )
            s.add(draft_doc)
            s.flush()
            draft_chunk = KnowledgeChunk(
                hospital_id=hosp_a.id,
                document_id=draft_doc.id,
                chunk_index=0,
                chunk_text=draft_doc.content,
            )
            s.add(draft_chunk)

            # Seed Patient A1 journey, action_intent, recovery_task, handoff_task, audit_event
            j_a1 = PatientJourney(
                hospital_id=hosp_a.id,
                patient_id=pat_a1.id,
                channel="WEB",
                current_state="HUMAN_HANDOFF",
            )
            s.add(j_a1)
            s.flush()
            intent_a1 = ActionIntent(
                hospital_id=hosp_a.id,
                journey_id=j_a1.id,
                patient_id=pat_a1.id,
                action_type="BOOK_APPOINTMENT",
                idempotency_key=f"p10b-pat-a1-{suffix}",
                request_fingerprint="sha256:a1",
                execution_status="VERIFIED_COMMITTED",
            )
            s.add(intent_a1)
            s.flush()
            rec_a1 = RecoveryTask(
                hospital_id=hosp_a.id,
                journey_id=j_a1.id,
                action_intent_id=intent_a1.id,
                workflow_state="VERIFIED_BOOKING",
                action_execution_status="VERIFIED_COMMITTED",
                idempotency_key=intent_a1.idempotency_key,
                failure_category="DB_TIMEOUT",
                resolution_status="RECONCILED",
            )
            handoff_a1 = HandoffTask(
                hospital_id=hosp_a.id,
                journey_id=j_a1.id,
                patient_id=pat_a1.id,
                escalation_reason="PATIENT_REQUESTED_HUMAN",
                summary="Assigned to coordinator",
                priority="HIGH",
                assigned_staff_id=coord_a.id,
                assigned_at=utc_now(),
                resolution_status="ASSIGNED",
                escalation_deadline=utc_now() + timedelta(minutes=15),
            )
            audit_a1 = AuditEvent(
                hospital_id=hosp_a.id,
                journey_id=j_a1.id,
                actor_type="PATIENT",
                actor_id=pat_a1.id,
                event_type="PATIENT_ACTION_TEST",
                entity_type="action_intent",
                entity_id=intent_a1.id,
            )
            s.add_all([rec_a1, handoff_a1, audit_a1])

            # Create second synthetic tenant (Hospital B) + Patient B0 + Staff B0
            hosp_b = Hospital(
                code="OTHER-HOSP-P10B",
                name="Other Synthetic Hospital",
                timezone="Asia/Kolkata",
                is_synthetic=True,
                is_active=True,
            )
            s.add(hosp_b)
            s.flush()
            dept_b = Department(
                hospital_id=hosp_b.id,
                code="GEN-MED",
                name="General Medicine",
                is_active=True,
            )
            s.add(dept_b)
            s.flush()
            staff_b0 = StaffProfile(
                hospital_id=hosp_b.id,
                department_id=dept_b.id,
                staff_code="STF-OTH-001",
                full_name="Other Tenant Coordinator",
                role="COORDINATOR",
                email="other.coord@otherhosp.example",
                is_active=True,
            )
            pat_b0 = Patient(
                hospital_id=hosp_b.id,
                mrn="MRN-OTH-9001",
                full_name="Other Tenant Patient",
                phone="+91-99999-90001",
                preferred_language="en",
                is_synthetic=True,
                is_active=True,
            )
            s.add_all([staff_b0, pat_b0])
            s.flush()
            j_b0 = PatientJourney(
                hospital_id=hosp_b.id,
                patient_id=pat_b0.id,
                channel="WEB",
                current_state="HUMAN_HANDOFF",
            )
            s.add(j_b0)
            s.flush()
            handoff_b0 = HandoffTask(
                hospital_id=hosp_b.id,
                journey_id=j_b0.id,
                patient_id=pat_b0.id,
                escalation_reason="OTHER_HOSP_TEST",
                priority="MEDIUM",
                assigned_staff_id=staff_b0.id,
                assigned_at=utc_now(),
                resolution_status="ASSIGNED",
                escalation_deadline=utc_now() + timedelta(minutes=15),
            )
            s.add(handoff_b0)
            s.commit()

        # Apply Phase 10B hardened RLS SQL TWICE in isolated schema (verifying transactional repeatability)
        sql_path = _REPO_ROOT / "database" / "sql" / "phase10a_least_privilege_rls.sql"
        adapted_sql = _adapt_sql_to_isolated_env(
            sql_path.read_text(encoding="utf-8"),
            schema_name=schema_name,
            app_role=rls_role,
            worker_role=worker_role,
        )
        with admin_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text(f'SET search_path TO "{schema_name}", extensions, public'))
            conn.execute(text(adapted_sql))
            # Execute a second time to verify idempotency/repeatability
            conn.execute(text(adapted_sql))
            # Set generated test passwords outside SQL migration file
            conn.execute(text(f"ALTER ROLE \"{rls_role}\" WITH PASSWORD '{rls_pass}'"))
            conn.execute(text(f"ALTER ROLE \"{worker_role}\" WITH PASSWORD '{worker_pass}'"))

        # Provision server-controlled immutable Supabase subject links
        coord_sub = uuid.uuid4()
        nurse_sub = uuid.uuid4()
        pat_a0_sub = uuid.uuid4()
        inactive_sub = uuid.uuid4()

        with admin_engine.connect() as conn:
            conn.execute(text(f'SET search_path TO "{schema_name}", extensions, public'))
            conn.execute(
                text(
                    f"""
                    INSERT INTO "{schema_name}".supabase_identity_links
                        (supabase_user_id, hospital_id, actor_type, staff_id, patient_id, expected_email, is_active)
                    VALUES
                        (:coord_sub, :hosp_a, 'STAFF', :coord_id, NULL, :coord_email, true),
                        (:nurse_sub, :hosp_a, 'STAFF', :nurse_id, NULL, :nurse_email, true),
                        (:pat_sub, :hosp_a, 'PATIENT', NULL, :pat_a0_id, 'aditi.synth@navacare.example', true),
                        (:inact_sub, :hosp_a, 'PATIENT', NULL, :pat_a1_id, NULL, false)
                    """
                ),
                {
                    "coord_sub": coord_sub,
                    "nurse_sub": nurse_sub,
                    "pat_sub": pat_a0_sub,
                    "inact_sub": inactive_sub,
                    "hosp_a": hosp_a.id,
                    "coord_id": coord_a.id,
                    "coord_email": coord_a.email,
                    "nurse_id": nurse_a.id,
                    "nurse_email": nurse_a.email,
                    "pat_a0_id": pat_a0.id,
                    "pat_a1_id": pat_a1.id,
                },
            )
            conn.commit()

        rls_engine = _make_rls_engine(
            db_url, username=rls_role, password=rls_pass, schema_name=schema_name
        )
        worker_engine = _make_rls_engine(
            db_url, username=worker_role, password=worker_pass, schema_name=schema_name
        )
        rls_factory = sessionmaker(
            bind=rls_engine,
            class_=Session,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
        )
        worker_factory = sessionmaker(
            bind=worker_engine,
            class_=Session,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
        )

        yield {
            "settings": settings,
            "db_url": db_url,
            "schema_name": schema_name,
            "rls_role": rls_role,
            "worker_role": worker_role,
            "admin_engine": admin_engine,
            "admin_factory": admin_factory,
            "rls_factory": rls_factory,
            "worker_factory": worker_factory,
            "hosp_a_id": hosp_a.id,
            "hosp_b_id": hosp_b.id,
            "coord_a": coord_a,
            "nurse_a": nurse_a,
            "pat_a0": pat_a0,
            "pat_a1": pat_a1,
            "pat_b0": pat_b0,
            "doc_a": doc_a,
            "slots_a": slots_a,
            "draft_doc_id": draft_doc.id,
            "draft_chunk_id": draft_chunk.id,
            "intent_a1_id": intent_a1.id,
            "j_a1_id": j_a1.id,
            "rec_a1_id": rec_a1.id,
            "handoff_a1_id": handoff_a1.id,
            "handoff_b0_id": handoff_b0.id,
            "audit_a1_id": audit_a1.id,
            "slot_a1_booked_id": slot_a1_booked.id,
            "slot_blocked_id": slot_blocked.id,
            "coord_sub": coord_sub,
            "nurse_sub": nurse_sub,
            "pat_a0_sub": pat_a0_sub,
            "inactive_sub": inactive_sub,
        }
    finally:
        clear_active_tenant_context()
        if rls_engine is not None:
            rls_engine.dispose()
        if worker_engine is not None:
            worker_engine.dispose()
        if iso_engine is not None:
            iso_engine.dispose()
        with admin_engine.connect() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE'))
            conn.commit()
            for role_name in (rls_role, worker_role):
                conn.execute(text(f'REVOKE ALL ON SCHEMA extensions FROM "{role_name}"'))
                conn.execute(text(f'REVOKE ALL ON SCHEMA public FROM "{role_name}"'))
                conn.execute(text(f'DROP ROLE IF EXISTS "{role_name}"'))
            conn.commit()
        admin_engine.dispose()


def _make_jwt(
    *,
    sub: str,
    email: str | None = None,
    email_verified: bool = True,
    phone: str | None = None,
    phone_verified: bool = True,
    exp_offset: int = 300,
    aud: str = "authenticated",
    iss: str = "https://synth.supabase.co/auth/v1",
    app_metadata: dict | None = None,
    user_metadata: dict | None = None,
    secret: str = _TEST_JWT_SECRET,
) -> str:
    payload: dict = {
        "sub": sub,
        "aud": aud,
        "iss": iss,
        "exp": int(time.time()) + exp_offset,
    }
    if email is not None:
        payload["email"] = email
        payload["email_verified"] = email_verified
    if phone is not None:
        payload["phone"] = phone
        payload["phone_verified"] = phone_verified
    if app_metadata:
        payload["app_metadata"] = app_metadata
    if user_metadata:
        payload["user_metadata"] = user_metadata
    return jwt.encode(payload, secret, algorithm="HS256")


def test_preflight_sql_and_security_definer_hardening(phase10a_env: dict) -> None:
    """Verify read-only preflight inspection, NOBYPASSRLS roles, and hardened SECURITY DEFINER resolver."""
    schema_name = phase10a_env["schema_name"]
    rls_role = phase10a_env["rls_role"]
    worker_role = phase10a_env["worker_role"]
    admin_engine = phase10a_env["admin_engine"]

    preflight_sql = (
        _REPO_ROOT / "database" / "sql" / "phase10b_preflight_inspect.sql"
    ).read_text(encoding="utf-8")
    adapted_preflight = _adapt_sql_to_isolated_env(
        preflight_sql,
        schema_name=schema_name,
        app_role=rls_role,
        worker_role=worker_role,
    )
    with admin_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(text(f'SET search_path TO "{schema_name}", extensions, public'))
        conn.execute(text(adapted_preflight))

    with admin_engine.connect() as conn:
        roles = conn.execute(
            text(
                """
                SELECT rolname, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb
                FROM pg_roles
                WHERE rolname = ANY(:names)
                """
            ),
            {"names": [rls_role, worker_role]},
        ).all()
        assert len(roles) == 2
        for r in roles:
            assert r.rolsuper is False
            assert r.rolbypassrls is False
            assert r.rolcreaterole is False
            assert r.rolcreatedb is False

        for fn_name in ("careloop_resolve_supabase_actor", "careloop_patient_can_update_slot"):
            fn_info = conn.execute(
                text(
                    """
                    SELECT pg_get_userbyid(p.proowner) AS owner_name, p.prosecdef, p.proconfig
                    FROM pg_proc p
                    JOIN pg_namespace n ON n.oid = p.pronamespace
                    WHERE n.nspname = :schema_name AND p.proname = :fn_name
                    """
                ),
                {"schema_name": schema_name, "fn_name": fn_name},
            ).one()
            assert fn_info.prosecdef is True
            assert fn_info.owner_name not in {rls_role, worker_role}
            assert any("search_path=pg_catalog" in str(cfg) for cfg in (fn_info.proconfig or []))

        # Verify column-scoped UPDATE privileges on appointment_slots and knowledge_chunks
        col_privs = conn.execute(
            text(
                """
                SELECT table_name, column_name
                FROM information_schema.column_privileges
                WHERE table_schema = :schema_name
                  AND grantee = :app_role
                  AND table_name IN ('appointment_slots', 'knowledge_chunks')
                  AND privilege_type = 'UPDATE'
                ORDER BY table_name, column_name
                """
            ),
            {"schema_name": schema_name, "app_role": rls_role},
        ).all()
        assert {(r.table_name, r.column_name) for r in col_privs} == {
            ("appointment_slots", "hold_expires_at"),
            ("appointment_slots", "status"),
            ("appointment_slots", "updated_at"),
            ("appointment_slots", "version"),
            ("knowledge_chunks", "embedding"),
            ("knowledge_chunks", "embedding_model"),
            ("knowledge_chunks", "metadata_json"),
            ("knowledge_chunks", "updated_at"),
        }

        # Verify CareLoop functions revoke EXECUTE from PUBLIC, anon, and authenticated
        fn_acls = conn.execute(
            text(
                """
                SELECT p.proname, COALESCE(grantee.rolname, 'PUBLIC') AS grantee
                FROM pg_proc p
                JOIN pg_namespace n ON n.oid = p.pronamespace
                CROSS JOIN LATERAL aclexplode(COALESCE(p.proacl, acldefault('f', p.proowner))) AS acl
                LEFT JOIN pg_roles grantee ON grantee.oid = acl.grantee
                WHERE n.nspname = :schema_name
                  AND p.proname LIKE 'careloop\\_%' ESCAPE '\\'
                """
            ),
            {"schema_name": schema_name},
        ).all()
        assert not any(r.grantee in {"PUBLIC", "anon", "authenticated"} for r in fn_acls)


def test_supabase_jwt_impersonation_and_identity_hardening(phase10a_env: dict) -> None:
    """Verify immutable sub mapping, impersonation/mismatch rejection, and prod guards under NOBYPASSRLS."""
    prod_settings = Settings(
        _env_file=None,
        app_env="production",
        database_url=phase10a_env["db_url"],
        supabase_url="https://synth.supabase.co",
        supabase_jwt_secret=_TEST_JWT_SECRET,
        demo_auth_enabled=True,
        fault_injection_enabled=True,
        cors_allowed_origins="https://careloop-ai.vercel.app",
        rate_limit_enabled=True,
        rate_limit_requests_per_minute=60,
        rate_limit_voice_per_minute=3,
    )
    assert prod_settings.is_demo_auth_active is False
    assert prod_settings.is_fault_injection_active is False
    assert prod_settings.validate_production_security() == []

    bad_cors = Settings(
        _env_file=None,
        app_env="production",
        database_url=phase10a_env["db_url"],
        supabase_url="https://synth.supabase.co",
        supabase_jwt_secret=_TEST_JWT_SECRET,
        cors_allowed_origins="*",
    )
    assert any("Wildcard" in err for err in bad_cors.validate_production_security())

    app = create_app(prod_settings)
    app.dependency_overrides[get_settings] = lambda: prod_settings
    # Use real NOBYPASSRLS careloop_app session factory!
    app.dependency_overrides[get_db_session_factory] = lambda: phase10a_env["rls_factory"]
    client = TestClient(app)

    # 1. Production blocks demo-token issuance and demo_v1 tokens
    assert (
        client.post(
            "/api/v1/auth/demo-token",
            headers={"X-Demo-Bootstrap-Key": prod_settings.demo_auth_bootstrap_key.get_secret_value()},
            json={"hospital_code": HOSPITAL_CODE, "actor_type": "STAFF", "staff_code": "STF-SYN-002"},
        ).status_code
        == 401
    )
    dev_tok = create_synthetic_demo_token(
        Settings(_env_file=None, app_env="development"),
        hospital_id=phase10a_env["hosp_a_id"],
        actor_type="STAFF",
        actor_id=phase10a_env["coord_a"].id,
    )
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {dev_tok}"}).status_code == 401

    # 2. JWT impersonation & mismatch rejection
    unlinked_email_impersonation = _make_jwt(
        sub=str(uuid.uuid4()),
        email=phase10a_env["coord_a"].email,
        app_metadata={"hospital_id": str(phase10a_env["hosp_a_id"]), "staff_code": "STF-SYN-002"},
    )
    unlinked_patient_mrn_impersonation = _make_jwt(
        sub=str(uuid.uuid4()),
        phone=phase10a_env["pat_a0"].phone,
        app_metadata={"hospital_id": str(phase10a_env["hosp_a_id"]), "patient_mrn": "MRN-SYN-1001"},
    )
    mismatched_email = _make_jwt(
        sub=str(phase10a_env["coord_sub"]),
        email="spoofed@navacare.example",
    )
    unverified_email = _make_jwt(
        sub=str(phase10a_env["coord_sub"]),
        email=phase10a_env["coord_a"].email,
        email_verified=False,
    )
    mismatched_hospital = _make_jwt(
        sub=str(phase10a_env["coord_sub"]),
        email=phase10a_env["coord_a"].email,
        app_metadata={"hospital_id": str(phase10a_env["hosp_b_id"])},
    )
    mismatched_staff_code = _make_jwt(
        sub=str(phase10a_env["coord_sub"]),
        email=phase10a_env["coord_a"].email,
        app_metadata={"staff_code": "STF-SYN-004"},
    )
    mismatched_patient_mrn = _make_jwt(
        sub=str(phase10a_env["pat_a0_sub"]),
        email="aditi.synth@navacare.example",
        app_metadata={"patient_mrn": "MRN-SYN-1002"},
    )
    inactive_link = _make_jwt(sub=str(phase10a_env["inactive_sub"]))
    expired = _make_jwt(sub=str(phase10a_env["pat_a0_sub"]), exp_offset=-60)
    bad_sig = _make_jwt(sub=str(phase10a_env["pat_a0_sub"]), secret="wrong-secret-value-32chars-minimum")
    bad_aud = _make_jwt(sub=str(phase10a_env["pat_a0_sub"]), aud="anon")
    bad_iss = _make_jwt(sub=str(phase10a_env["pat_a0_sub"]), iss="https://evil.supabase.co/auth/v1")

    for idx, tok in enumerate((
        unlinked_email_impersonation,
        unlinked_patient_mrn_impersonation,
        mismatched_email,
        unverified_email,
        mismatched_hospital,
        mismatched_staff_code,
        mismatched_patient_mrn,
        inactive_link,
        expired,
        bad_sig,
        bad_aud,
        bad_iss,
        "not.a.jwt",
    )):
        assert client.get(
            "/api/v1/handoffs",
            headers={"Authorization": f"Bearer {tok}", "X-Forwarded-For": f"198.51.100.{idx + 1}"},
        ).status_code == 401

    # 3. Valid linked patient JWT cannot escalate via user_metadata or HTTP headers
    pat_jwt = _make_jwt(
        sub=str(phase10a_env["pat_a0_sub"]),
        email="aditi.synth@navacare.example",
        user_metadata={"role": "SUPERVISOR", "email_verified": True},
        app_metadata={"hospital_code": HOSPITAL_CODE, "patient_mrn": "MRN-SYN-1001"},
    )
    spoof_hdrs = {
        "Authorization": f"Bearer {pat_jwt}",
        "X-Role": "SUPERVISOR",
        "X-Hospital-Id": str(phase10a_env["hosp_b_id"]),
    }
    me_pat = client.get("/api/v1/auth/me", headers=spoof_hdrs)
    assert me_pat.status_code == 200
    assert me_pat.json()["actor_type"] == "PATIENT"
    assert me_pat.json()["role"] == "PATIENT"
    assert client.get("/api/v1/handoffs", headers=spoof_hdrs).status_code == 403

    # 4. Valid linked staff coordinator resolves via SECURITY DEFINER under NOBYPASSRLS
    staff_jwt = _make_jwt(
        sub=str(phase10a_env["coord_sub"]),
        email=phase10a_env["coord_a"].email,
        app_metadata={"hospital_code": HOSPITAL_CODE, "staff_code": "STF-SYN-002"},
    )
    staff_hdrs = {"Authorization": f"Bearer {staff_jwt}", "X-Forwarded-For": "203.0.113.10"}
    me_staff = client.get("/api/v1/auth/me", headers=staff_hdrs)
    assert me_staff.status_code == 200
    assert me_staff.json()["actor_type"] == "STAFF"
    assert me_staff.json()["role"] == "COORDINATOR"
    assert client.get("/api/v1/handoffs", headers=staff_hdrs).status_code == 200

    # Fault injection blocked in prod
    assert (
        client.post(
            "/api/v1/appointments",
            headers={**staff_hdrs, "X-CareLoop-Fault": "BEFORE_COMMIT"},
            json={
                "hospital_id": str(phase10a_env["hosp_a_id"]),
                "patient_id": str(phase10a_env["pat_a0"].id),
                "department_id": str(phase10a_env["doc_a"].department_id),
                "doctor_id": str(phase10a_env["doc_a"].id),
                "slot_id": str(phase10a_env["slots_a"][0].id),
            },
        ).status_code
        == 403
    )

    # 5. CORS & rate-limit checks
    cors_ok = client.options(
        "/api/v1/hospitals",
        headers={"Origin": "https://careloop-ai.vercel.app", "Access-Control-Request-Method": "GET"},
    )
    assert cors_ok.headers.get("access-control-allow-origin") == "https://careloop-ai.vercel.app"
    cors_bad = client.options(
        "/api/v1/hospitals",
        headers={"Origin": "https://evil-domain.example", "Access-Control-Request-Method": "GET"},
    )
    assert "access-control-allow-origin" not in cors_bad.headers

    for idx in range(4):
        r_lim = client.post(
            "/api/v1/voice/synthesize",
            headers={**staff_hdrs, "X-Forwarded-For": "203.0.113.55"},
            json={"text": "test", "language": "en"},
        )
        assert (r_lim.status_code != 429) if idx < 3 else (r_lim.status_code == 429)


def _assert_sql_denied(session_factory: sessionmaker[Session], sql_stmt: str, params: dict | None = None) -> None:
    """Execute SQL inside an isolated tx and assert PostgreSQL rejects or filters all rows (0 affected)."""
    with session_factory() as s:
        try:
            with s.begin():
                res = s.execute(text(sql_stmt), params or {})
                assert res.rowcount == 0, f"Expected 0 rows affected or ProgrammingError, got rowcount={res.rowcount}"
        except ProgrammingError:
            pass


def test_rls_unauthorized_reads_and_writes_rejected(phase10a_env: dict) -> None:
    """Test actual unauthorized SELECT, INSERT, and UPDATE rejections under NOBYPASSRLS."""
    rls_factory: sessionmaker[Session] = phase10a_env["rls_factory"]
    hosp_a_id = phase10a_env["hosp_a_id"]
    hosp_b_id = phase10a_env["hosp_b_id"]
    pat_a0 = phase10a_env["pat_a0"]
    pat_a1 = phase10a_env["pat_a1"]
    coord_a = phase10a_env["coord_a"]
    nurse_a = phase10a_env["nurse_a"]

    clear_active_tenant_context()
    # Unset context -> default deny on all patient/staff/operational tables
    with rls_factory() as s:
        assert s.execute(select(Patient)).scalars().all() == []
        assert s.execute(select(ActionIntent)).scalars().all() == []
        assert s.execute(select(PatientJourney)).scalars().all() == []
        assert s.execute(select(HandoffTask)).scalars().all() == []
        assert s.execute(select(RecoveryTask)).scalars().all() == []
        assert s.execute(select(AuditEvent)).scalars().all() == []

    # --- Patient A0 context attacks ---
    set_active_tenant_context(hospital_id=hosp_a_id, actor_type="PATIENT", actor_id=pat_a0.id)
    try:
        # 1. Patient modifying staff roles / profiles -> REJECTED
        _assert_sql_denied(
            rls_factory,
            "UPDATE staff_profiles SET role = 'SUPERVISOR' WHERE id = :id",
            {"id": nurse_a.id},
        )
        _assert_sql_denied(
            rls_factory,
            "INSERT INTO staff_profiles (hospital_id, staff_code, full_name, role) "
            "VALUES (:h, 'STF-EVIL', 'Evil', 'SUPERVISOR')",
            {"h": hosp_a_id},
        )

        # 2. Patient modifying approved knowledge & reading DRAFT knowledge -> REJECTED / hidden
        with rls_factory() as s:
            visible_docs = s.execute(select(KnowledgeDocument)).scalars().all()
            assert all(d.approval_status == "APPROVED" and d.is_active for d in visible_docs)
            assert all(d.id != phase10a_env["draft_doc_id"] for d in visible_docs)
            visible_chunks = s.execute(select(KnowledgeChunk)).scalars().all()
            assert all(c.id != phase10a_env["draft_chunk_id"] for c in visible_chunks)

            # 3. Patient reading another patient's action/journey/handoff/recovery/audit records -> 0 rows
            assert s.execute(select(ActionIntent).where(ActionIntent.id == phase10a_env["intent_a1_id"])).scalar_one_or_none() is None
            assert s.execute(select(PatientJourney).where(PatientJourney.id == phase10a_env["j_a1_id"])).scalar_one_or_none() is None
            assert s.execute(select(HandoffTask).where(HandoffTask.id == phase10a_env["handoff_a1_id"])).scalar_one_or_none() is None
            assert s.execute(select(RecoveryTask).where(RecoveryTask.id == phase10a_env["rec_a1_id"])).scalar_one_or_none() is None
            assert s.execute(select(AuditEvent).where(AuditEvent.id == phase10a_env["audit_a1_id"])).scalar_one_or_none() is None

        _assert_sql_denied(
            rls_factory,
            "UPDATE knowledge_documents SET content = 'hacked' WHERE hospital_id = :h",
            {"h": hosp_a_id},
        )
        _assert_sql_denied(
            rls_factory,
            "UPDATE knowledge_chunks SET chunk_text = 'hacked' WHERE hospital_id = :h",
            {"h": hosp_a_id},
        )
        _assert_sql_denied(
            rls_factory,
            "UPDATE knowledge_chunks SET embedding_model = 'tampered' WHERE hospital_id = :h",
            {"h": hosp_a_id},
        )
        _assert_sql_denied(
            rls_factory,
            "INSERT INTO action_intents "
            "(hospital_id, journey_id, patient_id, action_type, idempotency_key, request_fingerprint) "
            "VALUES (:h, :j, :p, 'BOOK_APPOINTMENT', 'evil-key', 'sha256:x')",
            {"h": hosp_a_id, "j": phase10a_env["j_a1_id"], "p": pat_a1.id},
        )
        _assert_sql_denied(
            rls_factory,
            "UPDATE recovery_tasks SET resolution_status = 'RECONCILED' WHERE id = :id",
            {"id": phase10a_env["rec_a1_id"]},
        )

        # 4. Patient acknowledging a handoff -> REJECTED
        _assert_sql_denied(
            rls_factory,
            "UPDATE handoff_tasks SET acknowledged_at = now(), resolution_status = 'ACKNOWLEDGED' "
            "WHERE id = :id",
            {"id": phase10a_env["handoff_a1_id"]},
        )

        # 4b. Patient modifying, releasing, or reserving another patient's booked slot or blocked slot -> REJECTED
        _assert_sql_denied(
            rls_factory,
            "UPDATE appointment_slots SET status = 'AVAILABLE' WHERE id = :id",
            {"id": phase10a_env["slot_a1_booked_id"]},
        )
        _assert_sql_denied(
            rls_factory,
            "UPDATE appointment_slots SET status = 'BOOKED' WHERE id = :id",
            {"id": phase10a_env["slot_a1_booked_id"]},
        )
        _assert_sql_denied(
            rls_factory,
            "UPDATE appointment_slots SET status = 'BLOCKED' WHERE id = :id",
            {"id": phase10a_env["slot_a1_booked_id"]},
        )
        _assert_sql_denied(
            rls_factory,
            "UPDATE appointment_slots SET status = 'AVAILABLE' WHERE id = :id",
            {"id": phase10a_env["slot_blocked_id"]},
        )
        _assert_sql_denied(
            rls_factory,
            "UPDATE appointment_slots SET slot_start = now() + interval '10 days' WHERE id = :id",
            {"id": phase10a_env["slots_a"][1].id},
        )
        _assert_sql_denied(
            rls_factory,
            "UPDATE appointment_slots SET status = 'BOOKED' WHERE id = :id",
            {"id": phase10a_env["slots_a"][1].id},
        )

        # 4c. Edge cases for careloop_app_update_slots / careloop_patient_can_update_slot:
        #   - Slot previously booked and cancelled by pat_a0, now booked by pat_a2 -> pat_a0 CANNOT release/modify
        #   - pat_a0 has COMMIT_PENDING journey + IN_PROGRESS intent for slots_a[7] -> CANNOT book/modify slots_a[8]
        admin_factory: sessionmaker[Session] = phase10a_env["admin_factory"]
        doc_a = phase10a_env["doc_a"]
        slot_rebooked_id = phase10a_env["slots_a"][6].id
        slot_diff_target_id = phase10a_env["slots_a"][7].id
        slot_diff_other_id = phase10a_env["slots_a"][8].id
        edge_cleanup_intent_ids: list[uuid.UUID] = []
        edge_cleanup_journey_ids: list[uuid.UUID] = []
        with admin_factory() as s_adm:
            with s_adm.begin():
                pat_a2 = Patient(
                    hospital_id=hosp_a_id,
                    mrn=f"MRN-EDGE-{uuid.uuid4().hex[:8]}",
                    full_name="Patient A2 Edge",
                    phone="+15550009992",
                    is_synthetic=True,
                    is_active=True,
                )
                s_adm.add(pat_a2)
                s_adm.flush()

                j_a0_hist = PatientJourney(
                    hospital_id=hosp_a_id,
                    patient_id=pat_a0.id,
                    channel="WEB",
                    current_state="CANCELLED",
                    intent_type="CANCEL_APPOINTMENT",
                )
                j_a0_fake_cancel = PatientJourney(
                    hospital_id=hosp_a_id,
                    patient_id=pat_a0.id,
                    channel="WEB",
                    current_state="COMMIT_PENDING",
                    intent_type="CANCEL_APPOINTMENT",
                )
                j_a0_other_commit = PatientJourney(
                    hospital_id=hosp_a_id,
                    patient_id=pat_a0.id,
                    channel="WEB",
                    current_state="COMMIT_PENDING",
                    intent_type="BOOK_APPOINTMENT",
                )
                s_adm.add_all([j_a0_hist, j_a0_fake_cancel, j_a0_other_commit])
                s_adm.flush()
                edge_cleanup_journey_ids.extend([j_a0_fake_cancel.id, j_a0_other_commit.id])

                s_adm.add_all(
                    [
                        Appointment(
                            hospital_id=hosp_a_id,
                            patient_id=pat_a0.id,
                            department_id=doc_a.department_id,
                            doctor_id=doc_a.id,
                            slot_id=slot_rebooked_id,
                            journey_id=j_a0_hist.id,
                            booking_reference=f"BK-EA0-{uuid.uuid4().hex[:6]}",
                            status="CANCELLED",
                            cancelled_at=utc_now(),
                            cancelled_by_type="PATIENT",
                            cancelled_by_id=pat_a0.id,
                        ),
                        Appointment(
                            hospital_id=hosp_a_id,
                            patient_id=pat_a2.id,
                            department_id=doc_a.department_id,
                            doctor_id=doc_a.id,
                            slot_id=slot_rebooked_id,
                            booking_reference=f"BK-EA2-{uuid.uuid4().hex[:6]}",
                            status="CONFIRMED",
                        ),
                    ]
                )
                slot_rebooked = s_adm.get(AppointmentSlot, slot_rebooked_id)
                assert slot_rebooked is not None
                slot_rebooked.status = "BOOKED"

                intent_cancel_rebooked = ActionIntent(
                    hospital_id=hosp_a_id,
                    journey_id=j_a0_fake_cancel.id,
                    patient_id=pat_a0.id,
                    action_type="CANCEL_APPOINTMENT",
                    idempotency_key=f"edge-cancel-{uuid.uuid4().hex[:8]}",
                    request_fingerprint="sha256:edge-cancel",
                    execution_status="IN_PROGRESS",
                    payload={"slot_id": str(slot_rebooked_id)},
                )
                intent_book_target = ActionIntent(
                    hospital_id=hosp_a_id,
                    journey_id=j_a0_other_commit.id,
                    patient_id=pat_a0.id,
                    action_type="BOOK_APPOINTMENT",
                    idempotency_key=f"edge-book-{uuid.uuid4().hex[:8]}",
                    request_fingerprint="sha256:edge-book",
                    execution_status="IN_PROGRESS",
                    payload={"slot_id": str(slot_diff_target_id)},
                )
                s_adm.add_all([intent_cancel_rebooked, intent_book_target])
                s_adm.flush()
                edge_cleanup_intent_ids.extend([intent_cancel_rebooked.id, intent_book_target.id])

        try:
            # Must reject even with prior CANCELLED row + IN_PROGRESS cancel intent for that slot
            _assert_sql_denied(
                rls_factory,
                "UPDATE appointment_slots SET status = 'AVAILABLE' WHERE id = :id",
                {"id": slot_rebooked_id},
            )
            _assert_sql_denied(
                rls_factory,
                "UPDATE appointment_slots SET status = 'BOOKED' WHERE id = :id",
                {"id": slot_rebooked_id},
            )
            _assert_sql_denied(
                rls_factory,
                "UPDATE appointment_slots SET status = 'BLOCKED' WHERE id = :id",
                {"id": slot_rebooked_id},
            )
            # Must reject modifying a DIFFERENT available slot even with COMMIT_PENDING + IN_PROGRESS intent for slots_a[7]
            _assert_sql_denied(
                rls_factory,
                "UPDATE appointment_slots SET status = 'BOOKED' WHERE id = :id",
                {"id": slot_diff_other_id},
            )
            _assert_sql_denied(
                rls_factory,
                "UPDATE appointment_slots SET status = 'AVAILABLE' WHERE id = :id",
                {"id": slot_diff_other_id},
            )
        finally:
            with admin_factory() as s_adm:
                with s_adm.begin():
                    assert s_adm.get(AppointmentSlot, slot_rebooked_id).status == "BOOKED"
                    assert s_adm.get(AppointmentSlot, slot_diff_other_id).status == "AVAILABLE"
                    for jid in edge_cleanup_journey_ids:
                        j_row = s_adm.get(PatientJourney, jid)
                        if j_row is not None:
                            j_row.current_state = "FAILED"
                    for iid in edge_cleanup_intent_ids:
                        i_row = s_adm.get(ActionIntent, iid)
                        if i_row is not None:
                            i_row.execution_status = "CANCELLED"

        # 5. Patient modifying/deleting audit records -> REJECTED
        _assert_sql_denied(rls_factory, "UPDATE audit_events SET event_type = 'TAMPERED'")
        _assert_sql_denied(rls_factory, "DELETE FROM audit_events")

        # 6. Direct access to supabase_identity_links -> explicitly denied by privilege
        with rls_factory() as s:
            with pytest.raises(ProgrammingError):
                with s.begin():
                    s.execute(text("SELECT * FROM supabase_identity_links"))
    finally:
        clear_active_tenant_context()

    # --- Pooled connection cleanup verification ---
    with rls_factory() as s:
        assert s.execute(text("SELECT NULLIF(current_setting('app.current_hospital_id', true), '')")).scalar_one() is None
        assert s.execute(select(Patient)).scalars().all() == []
        assert s.execute(select(ActionIntent)).scalars().all() == []

    # --- Nurse Triage (unauthorized non-assigned staff) handoff reassignment, ack & resolve rejected by RLS ---
    set_active_tenant_context(hospital_id=hosp_a_id, actor_type="STAFF", actor_id=nurse_a.id)
    try:
        _assert_sql_denied(
            rls_factory,
            "UPDATE handoff_tasks SET assigned_staff_id = :nurse_id, acknowledged_at = NULL, resolution_status = 'ASSIGNED' "
            "WHERE id = :id",
            {"id": phase10a_env["handoff_a1_id"], "nurse_id": nurse_a.id},
        )
        _assert_sql_denied(
            rls_factory,
            "UPDATE handoff_tasks SET assigned_staff_id = :nurse_id, acknowledged_at = now(), resolution_status = 'ACKNOWLEDGED' "
            "WHERE id = :id",
            {"id": phase10a_env["handoff_a1_id"], "nurse_id": nurse_a.id},
        )
        _assert_sql_denied(
            rls_factory,
            "UPDATE handoff_tasks SET assigned_staff_id = :nurse_id, acknowledged_at = now(), resolved_at = now(), resolution_status = 'RESOLVED' "
            "WHERE id = :id",
            {"id": phase10a_env["handoff_a1_id"], "nurse_id": nurse_a.id},
        )
        _assert_sql_denied(
            rls_factory,
            "UPDATE handoff_tasks SET acknowledged_at = now(), resolution_status = 'ACKNOWLEDGED' "
            "WHERE id = :id",
            {"id": phase10a_env["handoff_a1_id"]},
        )
    finally:
        clear_active_tenant_context()

    # --- Staff Coordinator A context: cross-hospital isolation & audit immutability ---
    set_active_tenant_context(hospital_id=hosp_a_id, actor_type="STAFF", actor_id=coord_a.id)
    try:
        with rls_factory() as s:
            assert s.execute(select(Patient).where(Patient.hospital_id == hosp_b_id)).scalar_one_or_none() is None
            assert s.execute(select(HandoffTask).where(HandoffTask.id == phase10a_env["handoff_b0_id"])).scalar_one_or_none() is None
        _assert_sql_denied(
            rls_factory,
            "INSERT INTO patients (hospital_id, mrn, full_name, phone) VALUES (:h, 'MRN-X', 'Cross', '+91-90000-88888')",
            {"h": hosp_b_id},
        )
        _assert_sql_denied(
            rls_factory,
            "UPDATE staff_profiles SET role = 'SUPERVISOR' WHERE id = :id",
            {"id": coord_a.id},
        )
        _assert_sql_denied(rls_factory, "UPDATE audit_events SET event_type = 'TAMPERED'")
        _assert_sql_denied(rls_factory, "DELETE FROM audit_events")
    finally:
        clear_active_tenant_context()


def test_authorized_patient_lifecycle_and_worker_under_rls(phase10a_env: dict) -> None:
    """Verify registration, identification, booking, rescheduling, cancellation, and RecoveryWorker under NOBYPASSRLS."""
    prod_settings = Settings(
        _env_file=None,
        app_env="production",
        database_url=phase10a_env["db_url"],
        supabase_url="https://synth.supabase.co",
        supabase_jwt_secret=_TEST_JWT_SECRET,
        cors_allowed_origins="https://careloop-ai.vercel.app",
    )
    app = create_app(prod_settings)
    app.dependency_overrides[get_settings] = lambda: prod_settings
    app.dependency_overrides[get_db_session_factory] = lambda: phase10a_env["rls_factory"]
    client = TestClient(app)

    hosp_a_id = phase10a_env["hosp_a_id"]
    doc_a = phase10a_env["doc_a"]
    slot_book = phase10a_env["slots_a"][1]
    slot_resched = phase10a_env["slots_a"][2]

    staff_jwt = _make_jwt(
        sub=str(phase10a_env["coord_sub"]),
        email=phase10a_env["coord_a"].email,
        app_metadata={"hospital_code": HOSPITAL_CODE, "staff_code": "STF-SYN-002"},
    )
    nurse_jwt = _make_jwt(
        sub=str(phase10a_env["nurse_sub"]),
        email=phase10a_env["nurse_a"].email,
        app_metadata={"hospital_code": HOSPITAL_CODE, "staff_code": "STF-SYN-003"},
    )
    pat_jwt = _make_jwt(
        sub=str(phase10a_env["pat_a0_sub"]),
        email="aditi.synth@navacare.example",
        app_metadata={"hospital_code": HOSPITAL_CODE, "patient_mrn": "MRN-SYN-1001"},
    )
    staff_hdrs = {"Authorization": f"Bearer {staff_jwt}"}
    nurse_hdrs = {"Authorization": f"Bearer {nurse_jwt}"}
    pat_hdrs = {"Authorization": f"Bearer {pat_jwt}"}

    # 1. New patient registration (staff under NOBYPASSRLS)
    reg_res = client.post(
        "/api/v1/patients",
        headers=staff_hdrs,
        json={
            "hospital_id": str(hosp_a_id),
            "full_name": "Meera RLS Synthetic",
            "phone": "+91-98000-77123",
            "date_of_birth": "1992-05-14",
            "is_synthetic": True,
            "consents": [
                {
                    "consent_type": "APPOINTMENT_ORCHESTRATION",
                    "status": "GRANTED",
                    "policy_version": "v1",
                    "channel": "DESK",
                }
            ],
        },
    )
    assert reg_res.status_code == 201, reg_res.text
    new_mrn = reg_res.json()["patient"]["mrn"]

    # 2. Returning patient identification (both staff and self-scoped patient under NOBYPASSRLS)
    id_staff = client.post(
        "/api/v1/patients/identify",
        headers=staff_hdrs,
        json={"hospital_id": str(hosp_a_id), "mrn": new_mrn, "date_of_birth": "1992-05-14"},
    )
    assert id_staff.status_code == 200, id_staff.text

    id_self = client.post(
        "/api/v1/patients/identify",
        headers=pat_hdrs,
        json={"hospital_id": str(hosp_a_id), "mrn": "MRN-SYN-1001", "date_of_birth": "1991-04-12"},
    )
    assert id_self.status_code == 200, id_self.text

    # 3. Authorized patient booking -> read -> action/journey read -> reschedule -> cancel under NOBYPASSRLS
    book_res = client.post(
        "/api/v1/appointments",
        headers={**pat_hdrs, "Idempotency-Key": f"p10b-book-{uuid.uuid4().hex[:8]}"},
        json={
            "hospital_id": str(hosp_a_id),
            "patient_id": str(phase10a_env["pat_a0"].id),
            "department_id": str(doc_a.department_id),
            "doctor_id": str(doc_a.id),
            "slot_id": str(slot_book.id),
            "channel": "WEB",
        },
    )
    assert book_res.status_code == 201, book_res.text
    appt_id = book_res.json()["appointment"]["id"]
    action_id = book_res.json()["action_intent_id"]
    journey_id = book_res.json()["appointment"]["journey_id"]

    assert client.get(f"/api/v1/appointments/{appt_id}", headers=pat_hdrs).status_code == 200
    assert client.get(f"/api/v1/actions/{action_id}", headers=pat_hdrs).status_code == 200
    assert client.get(f"/api/v1/journeys/{journey_id}", headers=pat_hdrs).status_code == 200

    # Patient knowledge listing shows approved docs only
    k_res = client.get("/api/v1/knowledge/documents?approved_only=true", headers=pat_hdrs)
    assert k_res.status_code == 200
    assert all(item["approval_status"] == "APPROVED" for item in k_res.json()["items"])

    # Unauthorized handoff reassignment, acknowledgement & resolution via API (patient & non-assigned nurse)
    assert (
        client.post(f"/api/v1/handoffs/{phase10a_env['handoff_a1_id']}/acknowledge", headers=pat_hdrs).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/handoffs/{phase10a_env['handoff_a1_id']}/assign",
            headers=nurse_hdrs,
            json={"staff_id": str(phase10a_env["nurse_a"].id)},
        ).status_code
        == 403
    )
    assert (
        client.post(f"/api/v1/handoffs/{phase10a_env['handoff_a1_id']}/acknowledge", headers=nurse_hdrs).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/handoffs/{phase10a_env['handoff_a1_id']}/resolve",
            headers=nurse_hdrs,
            json={"resolution_notes": "Attempted unauthorized resolve"},
        ).status_code
        == 403
    )

    # Patient A0 cannot book another patient's already-booked slot via API
    assert (
        client.post(
            "/api/v1/appointments",
            headers={**pat_hdrs, "Idempotency-Key": f"p10b-steal-slot-{uuid.uuid4().hex[:8]}"},
            json={
                "hospital_id": str(hosp_a_id),
                "patient_id": str(phase10a_env["pat_a0"].id),
                "department_id": str(doc_a.department_id),
                "doctor_id": str(doc_a.id),
                "slot_id": str(phase10a_env["slot_a1_booked_id"]),
                "channel": "WEB",
            },
        ).status_code
        == 409
    )

    # Confirm booked/blocked slots and coord_a handoff remained untouched
    with phase10a_env["admin_factory"]() as s_chk:
        assert s_chk.get(AppointmentSlot, phase10a_env["slot_a1_booked_id"]).status == "BOOKED"
        assert s_chk.get(AppointmentSlot, phase10a_env["slot_blocked_id"]).status == "BLOCKED"
        hoff_chk = s_chk.get(HandoffTask, phase10a_env["handoff_a1_id"])
        assert hoff_chk.assigned_staff_id == phase10a_env["coord_a"].id
        assert hoff_chk.acknowledged_at is None
        assert hoff_chk.resolution_status == "ASSIGNED"

    resched_res = client.post(
        f"/api/v1/appointments/{appt_id}/reschedule",
        headers={**pat_hdrs, "Idempotency-Key": f"p10b-resched-{uuid.uuid4().hex[:8]}"},
        json={"new_slot_id": str(slot_resched.id), "reason": "Prefer later slot"},
    )
    assert resched_res.status_code == 200, resched_res.text
    assert resched_res.json()["previous_status"] == "RESCHEDULED"
    new_appt_id = resched_res.json()["appointment"]["id"]

    cancel_res = client.post(
        f"/api/v1/appointments/{new_appt_id}/cancel",
        headers={**pat_hdrs, "Idempotency-Key": f"p10b-cancel-{uuid.uuid4().hex[:8]}"},
        json={"cancellation_reason": "Schedule changed"},
    )
    assert cancel_res.status_code == 200, cancel_res.text
    assert cancel_res.json()["appointment"]["status"] == "CANCELLED"
    assert cancel_res.json()["appointment"]["slot"]["status"] == "AVAILABLE"

    # 4. RecoveryWorker under actual restricted careloop_worker NOBYPASSRLS role
    worker_factory: sessionmaker[Session] = phase10a_env["worker_factory"]
    clear_active_tenant_context()
    with worker_factory() as ws:
        assert ws.execute(select(ActionIntent)).scalars().all() == []
    with worker_factory() as ws:
        with pytest.raises(ProgrammingError):
            with ws.begin():
                ws.execute(text("SELECT * FROM patients"))
    with worker_factory() as ws:
        with pytest.raises(ProgrammingError):
            with ws.begin():
                ws.execute(text("SELECT * FROM knowledge_documents"))

    # Seed an abandoned COMMIT_UNKNOWN booking intent + an overdue handoff via admin_factory
    admin_factory: sessionmaker[Session] = phase10a_env["admin_factory"]
    old_ts = utc_now() - timedelta(minutes=5)
    planned_id = uuid.uuid4()
    abandoned_key = f"p10b-worker-abandoned-{uuid.uuid4().hex[:8]}"
    with admin_factory() as s:
        with managed_transaction(s):
            j_w = PatientJourney(
                hospital_id=hosp_a_id,
                patient_id=phase10a_env["pat_a0"].id,
                channel="WEB",
                current_state="COMMIT_UNKNOWN",
            )
            s.add(j_w)
            s.flush()
            intent_w = ActionIntent(
                hospital_id=hosp_a_id,
                journey_id=j_w.id,
                patient_id=phase10a_env["pat_a0"].id,
                action_type="BOOK_APPOINTMENT",
                idempotency_key=abandoned_key,
                request_fingerprint="sha256:worker",
                execution_status="COMMIT_UNKNOWN",
                payload={
                    "planned_appointment_id": str(planned_id),
                    "planned_booking_reference": f"CL-{uuid.uuid4().hex[:8].upper()}",
                    "department_id": str(doc_a.department_id),
                    "doctor_id": str(doc_a.id),
                    "slot_id": str(phase10a_env["slots_a"][3].id),
                },
                created_at=old_ts,
                updated_at=old_ts,
            )
            overdue_h = HandoffTask(
                hospital_id=hosp_a_id,
                journey_id=j_w.id,
                patient_id=phase10a_env["pat_a0"].id,
                escalation_reason="OVERDUE_TEST",
                priority="MEDIUM",
                assigned_staff_id=phase10a_env["coord_a"].id,
                assigned_at=old_ts,
                resolution_status="ASSIGNED",
                escalation_deadline=utc_now() - timedelta(minutes=2),
            )
            s.add_all([intent_w, overdue_h])

    worker = RecoveryWorker(
        worker_factory,
        worker_id="worker-p10b-restricted",
        settings=phase10a_env["settings"],
    )
    cycle = worker.run_once(abandoned_threshold_seconds=10)
    assert cycle["discovered_abandoned"] >= 1
    assert cycle["claimed"] >= 1
    assert cycle["overdue_handoffs_escalated"] >= 1
    assert any(
        o["outcome"] in {"VERIFIED_NOT_COMMITTED_RETRIED", "VERIFIED_COMMITTED"}
        for o in cycle["outcomes"]
    )
    assert get_active_tenant_context() is None


def test_rollback_sql_restores_permissions_and_preserves_data() -> None:
    """Verify rollback SQL cleanly removes runtime roles/policies/functions while preserving data."""
    settings = get_settings()
    if not settings.is_database_configured or settings.database_url is None:
        pytest.skip("DATABASE_URL not configured")

    db_url = normalize_database_url(settings.database_url.get_secret_value())
    suffix = uuid.uuid4().hex[:8]
    schema_name = f"careloop_test_rb_{suffix}"
    app_role = f"careloop_rb_app_{suffix}"
    wrk_role = f"careloop_rb_wrk_{suffix}"

    admin_engine = create_engine(db_url, poolclass=NullPool, connect_args={"connect_timeout": 10})
    with admin_engine.connect() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema_name}"'))
        conn.commit()

    alembic_cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(_BACKEND_DIR / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    alembic_cfg.cmd_opts = type("CmdOpts", (), {"x": [f"schema={schema_name}"]})()

    try:
        command.upgrade(alembic_cfg, "head")
        iso_engine = create_engine(db_url, poolclass=NullPool, connect_args={"connect_timeout": 10})

        @event.listens_for(iso_engine, "connect")
        def _set_path(dbapi_conn, _rec) -> None:
            cur = dbapi_conn.cursor()
            cur.execute(f'SET search_path TO "{schema_name}", extensions, public')
            cur.close()
            dbapi_conn.commit()

        iso_factory = sessionmaker(bind=iso_engine, class_=Session, autoflush=False, autocommit=False)
        with iso_factory() as s:
            before_summary = seed_synthetic_hospital(s)
        iso_engine.dispose()

        apply_sql = _adapt_sql_to_isolated_env(
            (_REPO_ROOT / "database" / "sql" / "phase10a_least_privilege_rls.sql").read_text(encoding="utf-8"),
            schema_name=schema_name,
            app_role=app_role,
            worker_role=wrk_role,
        )
        rollback_sql = _adapt_sql_to_isolated_env(
            (_REPO_ROOT / "database" / "sql" / "phase10b_rollback_rls.sql").read_text(encoding="utf-8"),
            schema_name=schema_name,
            app_role=app_role,
            worker_role=wrk_role,
        )

        with admin_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text(f'SET search_path TO "{schema_name}", extensions, public'))
            conn.execute(text(apply_sql))
            conn.execute(text(rollback_sql))

            # Verify roles and policies/functions are gone, RLS stays enabled, and all seeded rows remain intact
            roles_left = conn.execute(
                text("SELECT rolname FROM pg_roles WHERE rolname = ANY(:names)"),
                {"names": [app_role, wrk_role]},
            ).all()
            assert roles_left == []

            policies_left = conn.execute(
                text("SELECT policyname FROM pg_policies WHERE schemaname = :s"),
                {"s": schema_name},
            ).all()
            assert policies_left == []

            funcs_left = conn.execute(
                text(
                    "SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                    "WHERE n.nspname = :s AND p.proname LIKE 'careloop\\_%' ESCAPE '\\'"
                ),
                {"s": schema_name},
            ).all()
            assert funcs_left == []

            patients_count = conn.execute(
                text(f'SELECT count(*) FROM "{schema_name}".patients')
            ).scalar_one()
            assert patients_count == before_summary.patients
    finally:
        with admin_engine.connect() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE'))
            conn.commit()
            for role_name in (app_role, wrk_role):
                conn.execute(text(f'DROP ROLE IF EXISTS "{role_name}"'))
            conn.commit()
        admin_engine.dispose()
