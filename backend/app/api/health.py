"""Liveness and honest readiness endpoints."""

from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel

from app.ai.openai_client import get_cached_openai_verification
from app.core.config import Settings, get_settings
from app.db.session import probe_database_readiness
from app.voice.smallest_client import get_cached_smallest_verification

router = APIRouter(tags=["System"])

DependencyState = Literal["not_configured", "configured_unverified", "connected", "error"]


class HealthResponse(BaseModel):
    """Process liveness payload."""

    status: Literal["ok"]
    service: str
    version: str
    environment: str
    timestamp: datetime


class ReadinessChecks(BaseModel):
    """Per-dependency readiness state without fabricated health claims."""

    database: DependencyState
    supabase: DependencyState
    openai: DependencyState
    smallest_ai: DependencyState


class OpenAIVerificationInfo(BaseModel):
    """Timestamped OpenAI application verification details without paid per-poll probes."""

    configured: bool
    verified: bool
    status: str
    model: str | None = None
    verified_at: datetime | None = None
    latency_ms: float | None = None
    ttl_seconds: int
    note: str


class RecoveryWorkerInfo(BaseModel):
    """PostgreSQL-backed recovery worker configuration metadata."""

    mode: Literal["standalone_postgresql_worker"] = "standalone_postgresql_worker"
    poll_interval_seconds: float
    lease_seconds: int
    max_retries: int


class ReadinessResponse(BaseModel):
    """Service readiness payload keeping DB, OpenAI verification, and external readiness separate."""

    status: Literal["ready", "not_ready"]
    ready: bool
    database_ready: bool
    service: str
    version: str
    environment: str
    checks: ReadinessChecks
    openai_verification: OpenAIVerificationInfo
    recovery_worker: RecoveryWorkerInfo
    note: str
    timestamp: datetime


def _unverified_dependency_state(is_configured: bool) -> DependencyState:
    """Report configuration presence honestly for external services not verified."""
    return "configured_unverified" if is_configured else "not_configured"


@router.get(
    "/health",
    response_model=HealthResponse,
    status_code=status.HTTP_200_OK,
    summary="Process liveness check",
)
def get_health(settings: Settings = Depends(get_settings)) -> HealthResponse:
    """Confirm the FastAPI process is alive and responding."""
    return HealthResponse(
        status="ok",
        service=settings.app_name,
        version=settings.app_version,
        environment=settings.app_env,
        timestamp=datetime.now(timezone.utc),
    )


@router.get(
    "/ready",
    response_model=ReadinessResponse,
    responses={
        status.HTTP_200_OK: {"model": ReadinessResponse},
        status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ReadinessResponse},
    },
    summary="Honest dependency readiness check",
)
def get_readiness(
    response: Response,
    settings: Settings = Depends(get_settings),
) -> ReadinessResponse:
    """Report PostgreSQL SELECT 1, cached OpenAI verification, and unverified services honestly."""
    database_state, _db_detail = probe_database_readiness(settings)
    database_ready = database_state == "connected"

    cached_ai = get_cached_openai_verification(settings)
    if not settings.is_openai_configured:
        openai_state: DependencyState = "not_configured"
        ai_info = OpenAIVerificationInfo(
            configured=False,
            verified=False,
            status="not_configured",
            ttl_seconds=settings.openai_readiness_ttl_seconds,
            note="OPENAI_API_KEY is not configured.",
        )
    elif cached_ai is not None and cached_ai.verified:
        openai_state = "connected"
        ai_info = OpenAIVerificationInfo(
            configured=True,
            verified=True,
            status="verified",
            model=cached_ai.model,
            verified_at=cached_ai.verified_at,
            latency_ms=cached_ai.latency_ms,
            ttl_seconds=settings.openai_readiness_ttl_seconds,
            note=cached_ai.note,
        )
    elif cached_ai is not None and cached_ai.status == "error":
        openai_state = "error"
        ai_info = OpenAIVerificationInfo(
            configured=True,
            verified=False,
            status="error",
            model=cached_ai.model,
            verified_at=cached_ai.verified_at,
            latency_ms=cached_ai.latency_ms,
            ttl_seconds=settings.openai_readiness_ttl_seconds,
            note=cached_ai.note,
        )
    else:
        openai_state = "configured_unverified"
        ai_info = OpenAIVerificationInfo(
            configured=True,
            verified=False,
            status="configured_unverified",
            model=settings.openai_model,
            ttl_seconds=settings.openai_readiness_ttl_seconds,
            note=(
                "OPENAI_API_KEY is configured; run POST /api/v1/ai/verify for cached "
                "application-level verification without probing on every /ready poll."
            ),
        )

    cached_smallest = get_cached_smallest_verification(settings)
    if not settings.is_smallest_configured:
        smallest_state: DependencyState = "not_configured"
    elif cached_smallest is not None and cached_smallest.verified:
        smallest_state = "connected"
    elif cached_smallest is not None and cached_smallest.status == "error":
        smallest_state = "error"
    else:
        smallest_state = "configured_unverified"

    checks = ReadinessChecks(
        database=database_state,
        supabase=_unverified_dependency_state(settings.is_supabase_configured),
        openai=openai_state,
        smallest_ai=smallest_state,
    )

    # Smallest.ai and Supabase REST remain unverified in Phase 5, so overall ready stays False
    is_ready = False
    response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    if database_ready:
        if ai_info.verified:
            note = (
                "PostgreSQL (SELECT 1) and cached OpenAI integration verified. Overall application "
                "readiness remains not_ready because Smallest.ai and Supabase REST/Auth are not yet verified."
            )
        else:
            note = (
                "PostgreSQL connectivity verified via SELECT 1. Overall application readiness "
                "remains not_ready because OpenAI, Smallest.ai, and Supabase API integrations "
                "are not yet verified."
            )
    elif database_state == "error":
        note = (
            "PostgreSQL SELECT 1 probe failed. External AI and voice integrations are "
            "not yet verified."
        )
    else:
        note = (
            "Database is not configured and external AI and voice integrations are not "
            "yet verified."
        )

    return ReadinessResponse(
        status="not_ready",
        ready=is_ready,
        database_ready=database_ready,
        service=settings.app_name,
        version=settings.app_version,
        environment=settings.app_env,
        checks=checks,
        openai_verification=ai_info,
        recovery_worker=RecoveryWorkerInfo(
            poll_interval_seconds=settings.recovery_poll_interval_seconds,
            lease_seconds=settings.recovery_lease_seconds,
            max_retries=settings.recovery_max_retries,
        ),
        note=note,
        timestamp=datetime.now(timezone.utc),
    )
