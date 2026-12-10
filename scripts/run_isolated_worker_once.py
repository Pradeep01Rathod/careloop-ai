"""Run standalone RecoveryWorker or verification helper against an isolated demo schema."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import uuid

BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.core.fault_injection import active_fault_scope
from app.db.session import normalize_database_url
from app.models import Appointment
from app.workers.recovery_worker import RecoveryWorker


def main() -> None:
    parser = argparse.ArgumentParser(description="Run isolated-schema RecoveryWorker actions.")
    parser.add_argument("--schema", required=True)
    parser.add_argument("--action", choices=["worker-once", "worker-permanent-fail", "count-appointments"], required=True)
    parser.add_argument("--slot-id", default=None)
    args = parser.parse_args()

    settings = get_settings()
    assert settings.database_url is not None
    db_url = normalize_database_url(settings.database_url.get_secret_value())
    engine = create_engine(db_url, poolclass=NullPool, connect_args={"connect_timeout": 10})

    @event.listens_for(engine, "connect")
    def _set_search_path(dbapi_conn, _conn_record) -> None:
        cursor = dbapi_conn.cursor()
        cursor.execute(f'SET search_path TO "{args.schema}", extensions, public')
        cursor.close()
        dbapi_conn.commit()

    factory = sessionmaker(
        bind=engine,
        class_=Session,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )

    try:
        if args.action == "worker-once":
            worker = RecoveryWorker(factory, worker_id="jury-demo-worker-1")
            res = worker.run_once(abandoned_threshold_seconds=0)
            print(json.dumps(res))
        elif args.action == "worker-permanent-fail":
            worker = RecoveryWorker(factory, worker_id="jury-demo-worker-2")
            with active_fault_scope(frozenset({"PERMANENT_RECOVERY_FAILURE"})):
                res = worker.run_once(abandoned_threshold_seconds=0)
            print(json.dumps(res))
        elif args.action == "count-appointments":
            assert args.slot_id is not None
            with factory() as s:
                rows = (
                    s.execute(
                        select(Appointment).where(
                            Appointment.slot_id == uuid.UUID(args.slot_id)
                        )
                    )
                    .scalars()
                    .all()
                )
                print(
                    json.dumps(
                        {
                            "total_for_slot": len(rows),
                            "confirmed_for_slot": sum(
                                1 for r in rows if r.status == "CONFIRMED"
                            ),
                            "booking_references": [r.booking_reference for r in rows],
                        }
                    )
                )
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
