"""Database infrastructure, ORM base, session management, and readiness probes."""

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.db.exceptions import (
    DatabaseConnectionError,
    DatabaseError,
    DatabaseIntegrityError,
    DatabaseNotConfiguredError,
    DatabaseTimeoutError,
    sanitize_db_error,
)
from app.db.session import (
    create_db_engine,
    dispose_engine,
    get_db,
    get_engine,
    get_session_factory,
    managed_transaction,
    normalize_database_url,
    probe_database_readiness,
)

__all__ = [
    "Base",
    "TimestampMixin",
    "UUIDPrimaryKeyMixin",
    "DatabaseError",
    "DatabaseNotConfiguredError",
    "DatabaseConnectionError",
    "DatabaseIntegrityError",
    "DatabaseTimeoutError",
    "sanitize_db_error",
    "normalize_database_url",
    "create_db_engine",
    "get_engine",
    "dispose_engine",
    "get_session_factory",
    "get_db",
    "managed_transaction",
    "probe_database_readiness",
]
