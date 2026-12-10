"""Launch CareLoop FastAPI server bound to an isolated temporary PostgreSQL schema.

Used by scripts/demo_phase3_flow.ps1 and scripts/demo_phase4_recovery.ps1 so live
HTTP demonstrations never mutate public demonstration tables.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
import uuid

BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND_DIR))

from alembic import command
from alembic.config import Config as AlembicConfig
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool
import uvicorn

from app.core.config import get_settings
from app.db.seed import seed_synthetic_hospital
from app.db.session import get_db_session_factory, normalize_database_url
from app.main import create_app


def main() -> None:
    parser = argparse.ArgumentParser(description="Run isolated CareLoop demo server.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8010)
    parser.add_argument("--schema", default=None)
    args = parser.parse_args()

    settings = get_settings()
    if not settings.is_database_configured or settings.database_url is None:
        raise RuntimeError("DATABASE_URL is not configured.")

    db_url = normalize_database_url(settings.database_url.get_secret_value())
    schema_name = args.schema or f"careloop_demo_{uuid.uuid4().hex[:10]}"

    admin_engine = create_engine(db_url, poolclass=NullPool, connect_args={"connect_timeout": 10})
    with admin_engine.connect() as conn:
        conn.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{schema_name}"'))
        conn.commit()

    alembic_cfg = AlembicConfig(str(BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    alembic_cfg.cmd_opts = type("CmdOpts", (), {"x": [f"schema={schema_name}"]})()

    demo_engine = None
    try:
        command.upgrade(alembic_cfg, "head")
        demo_engine = create_engine(
            db_url,
            pool_size=6,
            max_overflow=4,
            pool_timeout=15,
            pool_pre_ping=True,
            connect_args={"connect_timeout": 10},
        )

        @event.listens_for(demo_engine, "connect")
        def _set_search_path(dbapi_conn, _conn_record) -> None:
            cursor = dbapi_conn.cursor()
            cursor.execute(f'SET search_path TO "{schema_name}", extensions, public')
            cursor.close()
            dbapi_conn.commit()

        factory = sessionmaker(
            bind=demo_engine,
            class_=Session,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
        )
        with factory() as s:
            seed_synthetic_hospital(s)

        app = create_app()
        app.dependency_overrides[get_db_session_factory] = lambda: factory

        print(f"CARELOOP_DEMO_SCHEMA={schema_name}", flush=True)
        print(f"CARELOOP_DEMO_READY=http://{args.host}:{args.port}", flush=True)
        uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    finally:
        if demo_engine is not None:
            demo_engine.dispose()
        with admin_engine.connect() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE'))
            conn.commit()
        admin_engine.dispose()


if __name__ == "__main__":
    main()
