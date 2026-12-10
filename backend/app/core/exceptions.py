"""Domain-specific exceptions and safe HTTP error mappings for CareLoop AI."""

from __future__ import annotations

from typing import Any


class CareLoopError(Exception):
    """Base domain exception with structured client-safe error metadata."""

    status_code: int = 400
    error_code: str = "CARELOOP_ERROR"
    default_message: str = "The request could not be completed."

    def __init__(
        self,
        message: str | None = None,
        *,
        error_code: str | None = None,
        status_code: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.message = message or self.default_message
        if error_code is not None:
            self.error_code = error_code
        if status_code is not None:
            self.status_code = status_code
        self.details = details or {}
        super().__init__(self.message)


class InvalidInputError(CareLoopError):
    status_code = 422
    error_code = "INVALID_INPUT"
    default_message = "The provided input is invalid."


class UnauthenticatedError(CareLoopError):
    status_code = 401
    error_code = "UNAUTHENTICATED"
    default_message = "Authentication is required to access this resource."


class UnauthorizedError(CareLoopError):
    status_code = 403
    error_code = "UNAUTHORIZED"
    default_message = "You are not authorized to perform this operation."


class HospitalNotFoundError(CareLoopError):
    status_code = 404
    error_code = "HOSPITAL_NOT_FOUND"
    default_message = "Requested hospital was not found or is inactive."


class DepartmentNotFoundError(CareLoopError):
    status_code = 404
    error_code = "DEPARTMENT_NOT_FOUND"
    default_message = "Requested department was not found or is inactive."


class DoctorNotFoundError(CareLoopError):
    status_code = 404
    error_code = "DOCTOR_NOT_FOUND"
    default_message = "Requested doctor was not found or is inactive."


class PatientNotFoundError(CareLoopError):
    status_code = 404
    error_code = "PATIENT_NOT_FOUND"
    default_message = "Matching patient record was not found."


class DuplicatePatientError(CareLoopError):
    status_code = 409
    error_code = "DUPLICATE_PATIENT"
    default_message = "A patient with these identifying details is already registered."


class SlotUnavailableError(CareLoopError):
    status_code = 409
    error_code = "SLOT_UNAVAILABLE"
    default_message = "The requested appointment slot is not available."


class AppointmentNotFoundError(CareLoopError):
    status_code = 404
    error_code = "APPOINTMENT_NOT_FOUND"
    default_message = "Requested appointment was not found."


class AppointmentStateError(CareLoopError):
    status_code = 409
    error_code = "APPOINTMENT_STATE_INVALID"
    default_message = "The appointment is not in a valid state for this operation."


class DuplicateBookingError(CareLoopError):
    status_code = 409
    error_code = "DUPLICATE_BOOKING"
    default_message = "Patient already holds an active confirmed appointment with this doctor."


class IdempotencyConflictError(CareLoopError):
    status_code = 409
    error_code = "IDEMPOTENCY_CONFLICT"
    default_message = (
        "Idempotency key has already been used with different request parameters."
    )


class ConcurrentBookingConflictError(CareLoopError):
    status_code = 409
    error_code = "CONCURRENT_BOOKING_CONFLICT"
    default_message = (
        "The slot was claimed concurrently by another request. Please select another slot."
    )


class DatabaseUnavailableError(CareLoopError):
    status_code = 503
    error_code = "DATABASE_UNAVAILABLE"
    default_message = "Database service is temporarily unavailable."


class UnknownTransactionOutcomeError(CareLoopError):
    status_code = 503
    error_code = "UNKNOWN_TRANSACTION_OUTCOME"
    default_message = (
        "Transaction outcome could not be verified after commit; "
        "no replacement appointment was created."
    )


class ActionNotFoundError(CareLoopError):
    status_code = 404
    error_code = "ACTION_NOT_FOUND"
    default_message = "Requested action intent was not found."


class JourneyNotFoundError(CareLoopError):
    status_code = 404
    error_code = "JOURNEY_NOT_FOUND"
    default_message = "Requested patient journey was not found."


class RecoveryTaskNotFoundError(CareLoopError):
    status_code = 404
    error_code = "RECOVERY_TASK_NOT_FOUND"
    default_message = "Requested recovery task was not found."


class RecoveryStateError(CareLoopError):
    status_code = 409
    error_code = "RECOVERY_STATE_INVALID"
    default_message = "The recovery task is not eligible for retry in its current state."
