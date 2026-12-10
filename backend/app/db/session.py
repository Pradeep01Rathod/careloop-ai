"""PostgreSQL engine creation, conservative pooling, sessions, and readiness probe."""

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
import re
from typing import Any, Literal

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.exc import IntegrityError, OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.core.config import Settings, get_settings
from app.db.exceptions import (
    DatabaseConnectionError,
    DatabaseError,
    DatabaseIntegrityError,
    DatabaseNotConfiguredError,
    DatabaseTimeoutError,
    sanitize_db_error,
)

_engine: Engine | None = None
_session_factory: sessionmaker[Session] | None = None
_engine_url_hash: int | None = None

# Request/task-scoped PostgreSQL RLS session context (strictly transaction-local via SET LOCAL)
# Tuple: (hospital_id, actor_type, actor_id, worker_id)
_TENANT_CONTEXT: ContextVar[tuple[str, str, str, str] | None] = ContextVar(
    "careloop_tenant_rls_context", default=None
)
_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE
)
_WORKER_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


def set_active_tenant_context(
    *, hospital_id: Any, actor_type: str, actor_id: Any
) -> None:
    """Bind server-verified tenant & actor context for pooled DB transactions."""
    hid = str(hospital_id)
    aid = str(actor_id)
    if not _UUID_RE.match(hid) or not _UUID_RE.match(aid) or actor_type not in {"STAFF", "PATIENT"}:
        raise ValueError("Invalid tenant/actor identifiers for RLS context.")
    _TENANT_CONTEXT.set((hid, actor_type, aid, ""))


def set_active_worker_context(*, hospital_id: Any, worker_id: str) -> None:
    """Bind explicit RecoveryWorker identity and hospital tenant context for RLS."""
    hid = str(hospital_id)
    wid = str(worker_id).strip()
    if not _UUID_RE.match(hid) or not _WORKER_ID_RE.match(wid):
        raise ValueError("Invalid hospital_id or worker_id for worker RLS context.")
    _TENANT_CONTEXT.set((hid, "RECOVERY_WORKER", "", wid))


def clear_active_tenant_context() -> None:
    """Clear async-task tenant context cleanly at end of HTTP request or worker cycle."""
    _TENANT_CONTEXT.set(None)


def get_active_tenant_context() -> tuple[str, str, str, str] | None:
    return _TENANT_CONTEXT.get()


def attach_rls_pool_listeners(engine: Engine) -> Engine:
    """Apply transaction-local RLS context on begin and reset on pool checkin."""
    if getattr(engine, "_careloop_rls_attached", False):
        return engine

    @event.listens_for(engine, "begin")
    def _on_begin(conn: Any) -> None:
        ctx = _TENANT_CONTEXT.get()
        if ctx is None:
            return
        hid, atype, aid, wid = ctx
        conn.execute(
            text(
                "SELECT set_config('app.current_hospital_id', :hid, true), "
                "set_config('app.current_actor_type', :atype, true), "
                "set_config('app.current_actor_id', :aid, true), "
                "set_config('app.current_worker_id', :wid, true)"
            ),
            {"hid": hid, "atype": atype, "aid": aid, "wid": wid},
        )

    @event.listens_for(engine, "checkin")
    def _on_checkin(dbapi_conn: Any, _conn_record: Any) -> None:
        try:
            cur = dbapi_conn.cursor()
            cur.execute(
                "RESET app.current_hospital_id; RESET app.current_actor_type; "
                "RESET app.current_actor_id; RESET app.current_worker_id;"
            )
            cur.close()
            if not getattr(dbapi_conn, "autocommit", True):
                dbapi_conn.commit()
        except Exception:
            try:
                dbapi_conn.rollback()
            except Exception:
                pass

    setattr(engine, "_careloop_rls_attached", True)
    return engine


def normalize_database_url(raw_url: str) -> str:
    """Normalize PostgreSQL connection URI to use the psycopg3 SQLAlchemy dialect."""
    cleaned = raw_url.strip()
    if cleaned.startswith("postgres://"):
        return "postgresql+psycopg://" + cleaned[len("postgres://") :]
    if cleaned.startswith("postgresql://"):
        return "postgresql+psycopg://" + cleaned[len("postgresql://") :]
    return cleaned


def _build_connect_args(settings: Settings, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    args: dict[str, Any] = {"connect_timeout": settings.db_connect_timeout_seconds}
    if extra:
        args.update(extra)
    return args


def create_db_engine(
    settings: Settings | None = None,
    *,
    connect_args: dict[str, Any] | None = None,
    use_null_pool: bool = False,
) -> Engine:
    """Create a SQLAlchemy 2 engine with conservative pooling for PostgreSQL."""
    cfg = settings or get_settings()
    if not cfg.is_database_configured or cfg.database_url is None:
        raise DatabaseNotConfiguredError("DATABASE_URL is not configured.")

    url = normalize_database_url(cfg.database_url.get_secret_value())
    merged_connect_args = _build_connect_args(cfg, connect_args)

    if use_null_pool:
        eng = create_engine(
            url,
            echo=cfg.db_echo,
            poolclass=NullPool,
            connect_args=merged_connect_args,
        )
        return attach_rls_pool_listeners(eng)

    eng = create_engine(
        url,
        echo=cfg.db_echo,
        pool_size=cfg.db_pool_size,
        max_overflow=cfg.db_max_overflow,
        pool_timeout=cfg.db_pool_timeout_seconds,
        pool_recycle=cfg.db_pool_recycle_seconds,
        pool_pre_ping=True,
        connect_args=merged_connect_args,
    )
    return attach_rls_pool_listeners(eng)


def get_engine(settings: Settings | None = None) -> Engine:
    """Return the shared lazily initialized SQLAlchemy engine."""
    global _engine, _session_factory, _engine_url_hash

    cfg = settings or get_settings()
    if not cfg.is_database_configured or cfg.database_url is None:
        raise DatabaseNotConfiguredError("DATABASE_URL is not configured.")

    url_hash = hash(cfg.database_url.get_secret_value())
    if _engine is None or _engine_url_hash != url_hash:
        if _engine is not None:
            _engine.dispose()
        _engine = create_db_engine(cfg)
        _session_factory = sessionmaker(
            bind=_engine,
            class_=Session,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
        )
        _engine_url_hash = url_hash
    return _engine


def get_session_factory(settings: Settings | None = None) -> sessionmaker[Session]:
    """Return the shared SQLAlchemy sessionmaker."""
    get_engine(settings)
    assert _session_factory is not None
    return _session_factory


def dispose_engine() -> None:
    """Dispose the shared engine and clear cached session factory."""
    global _engine, _session_factory, _engine_url_hash
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _session_factory = None
    _engine_url_hash = None


def get_db_session_factory() -> sessionmaker[Session]:
    """FastAPI dependency returning the SQLAlchemy sessionmaker (overridable in tests)."""
    return get_session_factory()


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a scoped SQLAlchemy Session."""
    factory = get_db_session_factory()
    session = factory()
    try:
        yield session
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


@contextmanager
def managed_transaction(session: Session) -> Generator[Session, None, None]:
    """Run operations inside an explicit ACID transaction with safe error mapping."""
    try:
        if session.in_transaction():
            with session.begin_nested():
                yield session
        else:
            with session.begin():
                yield session
    except IntegrityError as exc:
        session.rollback()
        raise DatabaseIntegrityError(sanitize_db_error(exc)) from exc
    except OperationalError as exc:
        session.rollback()
        msg = sanitize_db_error(exc)
        if "timeout" in msg.lower():
            raise DatabaseTimeoutError(msg) from exc
        raise DatabaseConnectionError(msg) from exc
    except SQLAlchemyError as exc:
        session.rollback()
        raise DatabaseError(sanitize_db_error(exc)) from exc


def probe_database_readiness(
    settings: Settings,
) -> tuple[Literal["not_configured", "connected", "error"], str]:
    """Execute a live SELECT 1 probe against PostgreSQL without leaking secrets."""
    if not settings.is_database_configured or settings.database_url is None:
        return "not_configured", "DATABASE_URL is not configured."

    probe_engine: Engine | None = None
    try:
        probe_engine = create_db_engine(
            settings,
            connect_args={"connect_timeout": min(settings.db_connect_timeout_seconds, 5)},
            use_null_pool=True,
        )
        with probe_engine.connect() as conn:
            result = conn.execute(text("SELECT 1")).scalar()
            if result == 1:
                return "connected", "PostgreSQL SELECT 1 succeeded."
            return "error", "PostgreSQL readiness query returned an unexpected result."
    except Exception as exc:
        return "error", sanitize_db_error(exc)
    finally:
        if probe_engine is not None:
            probe_engine.dispose()
