"""Safe database exception classes and credential-redacting error helpers."""

import re

_CREDENTIAL_URI_PATTERN = re.compile(r"([a-zA-Z0-9+._-]+://)([^:@/\s]+):([^@/\s]+)@")


def sanitize_db_error(exc: Exception) -> str:
    """Return a concise error message with any embedded credentials redacted."""
    message = f"{type(exc).__name__}: {exc}"
    redacted = _CREDENTIAL_URI_PATTERN.sub(r"\1***:***@", message)
    if len(redacted) > 300:
        return redacted[:297] + "..."
    return redacted


class DatabaseError(Exception):
    """Base error for CareLoop database infrastructure."""


class DatabaseNotConfiguredError(DatabaseError):
    """Raised when DATABASE_URL is absent or empty."""


class DatabaseConnectionError(DatabaseError):
    """Raised when a connection to PostgreSQL cannot be established."""


class DatabaseTimeoutError(DatabaseError):
    """Raised when a PostgreSQL operation exceeds its timeout."""


class DatabaseIntegrityError(DatabaseError):
    """Raised when a database constraint (FK, unique, check) is violated."""
