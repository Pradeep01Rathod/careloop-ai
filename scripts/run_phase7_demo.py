"""Reproducible Phase 7 Demonstration: Hospital Knowledge RAG & Accountable Human Handoff.

Demonstrates in an isolated temporary PostgreSQL schema (`careloop_demo_p7_<uuid>`):
  1. Idempotent pgvector embedding generation (`text-embedding-3-small`) for approved docs.
  2. Patient asks a hospital policy question -> CareLoop retrieves approved doc & cites source_reference.
  3. Patient asks an unsupported question -> CareLoop avoids hallucinating & offers human assistance.
  4. Patient requests staff -> Staff assigns, acknowledges, and resolves persistent HandoffTask with audit trail.

Never mutates `public` demonstration tables.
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
from app.models import Hospital, Patient, StaffProfile


def main() -> None:
    settings = get_settings()
    assert settings.database_url is not None
    if not settings.is_openai_configured:
        raise RuntimeError("OPENAI_API_KEY is required for Phase 7 live RAG demonstration.")

    db_url = normalize_database_url(settings.database_url.get_secret_value())
    schema_name = f"careloop_demo_p7_{uuid.uuid4().hex[:10]}"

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
            sup = s.execute(
                select(StaffProfile).where(
                    StaffProfile.hospital_id == hosp.id, StaffProfile.staff_code == "STF-SYN-004"
                )
            ).scalar_one()
            coord = s.execute(
                select(StaffProfile).where(
                    StaffProfile.hospital_id == hosp.id, StaffProfile.staff_code == "STF-SYN-002"
                )
            ).scalar_one()
            patient = s.execute(
                select(Patient).where(Patient.hospital_id == hosp.id, Patient.mrn == "MRN-SYN-1001")
            ).scalar_one()

        sup_headers = {
            "Authorization": f"Bearer {create_synthetic_demo_token(settings, hospital_id=hosp.id, actor_type='STAFF', actor_id=sup.id)}"
        }
        coord_headers = {
            "Authorization": f"Bearer {create_synthetic_demo_token(settings, hospital_id=hosp.id, actor_type='STAFF', actor_id=coord.id)}"
        }
        patient_headers = {
            "Authorization": f"Bearer {create_synthetic_demo_token(settings, hospital_id=hosp.id, actor_type='PATIENT', actor_id=patient.id)}"
        }

        app = create_app()
        app.dependency_overrides[get_db_session_factory] = lambda: factory
        client = TestClient(app)

        print("\n=== STEP 1: Idempotent Embedding Sync (text-embedding-3-small) ===")
        sync1 = client.post("/api/v1/knowledge/embeddings/sync", headers=sup_headers, json={}).json()
        sync2 = client.post("/api/v1/knowledge/embeddings/sync", headers=sup_headers, json={}).json()
        print(f"   First sync:  {json.dumps(sync1)}")
        print(f"   Second sync: {json.dumps(sync2)}")

        print("\n=== STEP 2: Approved Hospital Policy Question (Grounded RAG) ===")
        c_resp = client.post(
            "/api/v1/conversations",
            headers=patient_headers,
            json={
                "initial_message": "What should I bring for a Cardiology outpatient visit and do I need to fast?",
                "message_id": "demo-p7-1",
            },
        ).json()
        cid = c_resp["conversation_id"]
        print(f"   Answer: {c_resp['assistant_response']}")
        print(f"   Sources: {json.dumps(c_resp['knowledge_sources'], indent=2)}")
        assert c_resp["knowledge_sources"], "Expected grounded knowledge_sources citation in Step 2!"

        print("\n=== STEP 3: Unsupported Question (No Hallucination + Staff Offer) ===")
        u_resp = client.post(
            f"/api/v1/conversations/{cid}/messages",
            headers=patient_headers,
            json={
                "message": "What is the exact price of a full-body MRI and cafeteria timings?",
                "message_id": "demo-p7-2",
            },
        ).json()
        print(f"   Answer: {u_resp['assistant_response']}")
        print(f"   Sources: {u_resp['knowledge_sources']}")

        print("\n=== STEP 4: Accountable Staff Handoff Lifecycle ===")
        h_resp = client.post(
            f"/api/v1/conversations/{cid}/messages",
            headers=patient_headers,
            json={"message": "Speak to staff please", "message_id": "demo-p7-3"},
        ).json()
        hid = h_resp["handoff_status"]["id"]
        print(f"   Created Handoff: id={hid} status={h_resp['handoff_status']['resolution_status']} ack={h_resp['handoff_status']['acknowledged_at']}")

        assigned = client.post(
            f"/api/v1/handoffs/{hid}/assign",
            headers=sup_headers,
            json={"staff_id": str(coord.id), "note": "Assigning MRI pricing inquiry to coordinator"},
        ).json()
        print(f"   Assigned: owner={assigned['assigned_staff_name']} ({assigned['assigned_staff_role']}) status={assigned['resolution_status']} ack={assigned['acknowledged_at']}")

        acked = client.post(
            f"/api/v1/handoffs/{hid}/acknowledge",
            headers=coord_headers,
            json={"note": "Picked up inquiry"},
        ).json()
        print(f"   Acknowledged: status={acked['resolution_status']} ack_at={acked['acknowledged_at']}")

        resolved = client.post(
            f"/api/v1/handoffs/{hid}/resolve",
            headers=coord_headers,
            json={"resolution_notes": "Provided approved MRI schedule and fee sheet via reception desk."},
        ).json()
        print(f"   Resolved: status={resolved['resolution_status']} resolved_at={resolved['resolved_at']}")

        detail = client.get(f"/api/v1/handoffs/{hid}", headers=sup_headers).json()
        print(f"   Audit Events: {[e['event_type'] for e in detail['audit_history']]}")
    finally:
        if demo_engine is not None:
            demo_engine.dispose()
        with admin_engine.connect() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE'))
            conn.commit()
        admin_engine.dispose()


if __name__ == "__main__":
    main()
