"""Development/test-only reliability fault injection for CareLoop AI (Phase 4).

Strictly disabled outside development and test environments, and never available to
anonymous or patient callers. Supports injecting real transaction-boundary and worker
failures to prove deterministic recovery without fabricated success responses.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Literal

from app.core.auth import AuthContext
from app.core.config import Settings
from app.core.exceptions import (
    DatabaseUnavailableError,
    InvalidInputError,
    UnauthorizedError,
)

FaultPoint = Literal[
    "BEFORE_TX",
    "BEFORE_COMMIT",
    "AFTER_COMMIT_BEFORE_READBACK",
    "AFTER_READBACK_BEFORE_RESPONSE",
    "TEMP_DB_FAILURE",
    "WORKER_INTERRUPTION",
    "WORKER_LEASE_EXPIRATION",
    "PERMANENT_RECOVERY_FAILURE",
]

VALID_FAULT_POINTS: frozenset[str] = frozenset(
    {
        "BEFORE_TX",
        "BEFORE_COMMIT",
        "AFTER_COMMIT_BEFORE_READBACK",
        "AFTER_READBACK_BEFORE_RESPONSE",
        "TEMP_DB_FAILURE",
        "WORKER_INTERRUPTION",
        "WORKER_LEASE_EXPIRATION",
        "PERMANENT_RECOVERY_FAILURE",
    }
)


class InjectedFaultError(RuntimeError):
    """Controlled failure raised at an exact transaction or worker boundary."""

    def __init__(self, point: FaultPoint, message: str) -> None:
        self.point = point
        super().__init__(message)


class InjectedLeaseExpirationError(InjectedFaultError):
    """Simulated worker stall causing lease expiration without finalizing task."""


class InjectedPermanentRecoveryError(InjectedFaultError):
    """Simulated permanent failure forcing exhaustion/escalation."""


_ACTIVE_FAULTS: ContextVar[frozenset[FaultPoint]] = ContextVar(
    "careloop_active_faults", default=frozenset()
)


def parse_fault_header(
    header_value: str | None,
    *,
    auth: AuthContext,
    settings: Settings,
) -> frozenset[FaultPoint]:
    """Validate fault injection header; fail closed outside dev/test or non-staff."""
    if not header_value or not header_value.strip():
        return frozenset()

    if not settings.is_fault_injection_active:
        raise UnauthorizedError(
            "Fault injection is disabled outside development and test environments."
        )
    if auth.actor_type != "STAFF" or not auth.has_permission("fault_injection:trigger"):
        raise UnauthorizedError(
            "Only authorized hospital staff may invoke reliability fault injection in dev/test."
        )

    parsed: set[FaultPoint] = set()
    for part in header_value.split(","):
        cleaned = part.strip().upper()
        if not cleaned:
            continue
        if cleaned not in VALID_FAULT_POINTS:
            raise InvalidInputError(f"Unsupported fault injection point: {cleaned}")
        parsed.add(cleaned)  # type: ignore[arg-type]
    return frozenset(parsed)


@contextmanager
def active_fault_scope(
    faults: frozenset[FaultPoint],
) -> Generator[None, None, None]:
    """Bind validated fault points to the current execution context."""
    token = _ACTIVE_FAULTS.set(faults)
    try:
        yield
    finally:
        _ACTIVE_FAULTS.reset(token)


def maybe_inject_fault(point: FaultPoint) -> None:
    """Trigger controlled failure if `point` is active in the current context."""
    active = _ACTIVE_FAULTS.get()
    if point not in active:
        return
    if point == "TEMP_DB_FAILURE":
        raise DatabaseUnavailableError(
            "Injected temporary database connectivity failure."
        )
    if point == "WORKER_LEASE_EXPIRATION":
        raise InjectedLeaseExpirationError(
            point, "Injected worker stall simulating lease expiration."
        )
    if point == "PERMANENT_RECOVERY_FAILURE":
        raise InjectedPermanentRecoveryError(
            point, "Injected permanent recovery failure."
        )
    raise InjectedFaultError(point, f"Injected reliability fault at {point}.")
