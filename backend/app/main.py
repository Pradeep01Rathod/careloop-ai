"""FastAPI application entrypoint for CareLoop AI."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import logging

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.health import router as health_router
from app.api.v1 import api_v1_router
from app.core.config import Settings, get_settings
from app.core.exceptions import CareLoopError
from app.core.http_pool import close_loop_shared_http_client, close_shared_sync_http_client
from app.core.rate_limit import RateLimitMiddleware
from app.db.exceptions import DatabaseError
from app.db.session import clear_active_tenant_context, dispose_engine
from app.schemas.common import ErrorDetail, ErrorResponse

_startup_logger = logging.getLogger("careloop.startup")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Manage production startup checks, shared HTTP pools, and clean shutdown."""
    settings: Settings = getattr(app.state, "settings", None) or get_settings()
    if settings.app_env in {"staging", "production"}:
        issues = settings.validate_production_security()
        if issues:
            msg = "; ".join(issues)
            _startup_logger.error("Production startup validation failed: %s", msg)
            raise RuntimeError(f"CareLoop production startup blocked: {msg}")
    try:
        yield
    finally:
        clear_active_tenant_context()
        await close_loop_shared_http_client()
        close_shared_sync_http_client()
        dispose_engine()


def _error_response(
    status_code: int, code: str, message: str, details: dict | None = None
) -> JSONResponse:
    body = ErrorResponse(
        error=ErrorDetail(code=code, message=message, details=details or {})
    ).model_dump()
    return JSONResponse(status_code=status_code, content=body)


def _register_exception_handlers(application: FastAPI) -> None:
    @application.exception_handler(CareLoopError)
    async def handle_careloop_error(
        _request: Request, exc: CareLoopError
    ) -> JSONResponse:
        return _error_response(
            exc.status_code, exc.error_code, exc.message, exc.details
        )

    @application.exception_handler(RequestValidationError)
    async def handle_validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        safe_fields = [
            {
                "loc": [str(part) for part in err.get("loc", ())],
                "message": str(err.get("msg", "Invalid value")),
                "type": str(err.get("type", "value_error")),
            }
            for err in exc.errors()
        ]
        return _error_response(
            422,
            "INVALID_INPUT",
            "Request validation failed.",
            {"fields": safe_fields},
        )

    @application.exception_handler(DatabaseError)
    async def handle_database_error(
        _request: Request, _exc: DatabaseError
    ) -> JSONResponse:
        return _error_response(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "DATABASE_UNAVAILABLE",
            "Database service is temporarily unavailable.",
        )

    @application.exception_handler(Exception)
    async def handle_unexpected_error(
        _request: Request, _exc: Exception
    ) -> JSONResponse:
        return _error_response(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "INTERNAL_ERROR",
            "An unexpected internal error occurred.",
        )


def create_app(settings: Settings | None = None) -> FastAPI:
    """Construct and configure the CareLoop AI FastAPI application."""
    cfg = settings or get_settings()

    application = FastAPI(
        title=cfg.app_name,
        version=cfg.app_version,
        description=(
            "Voice-first patient journey orchestration platform. "
            "No promise without proof. No handoff without an owner."
        ),
        docs_url="/docs" if cfg.app_env in {"development", "test"} else None,
        redoc_url="/redoc" if cfg.app_env in {"development", "test"} else None,
        openapi_url="/openapi.json" if cfg.app_env in {"development", "test"} else None,
        lifespan=lifespan,
    )
    application.state.settings = cfg

    _register_exception_handlers(application)

    @application.middleware("http")
    async def _reset_tenant_context_middleware(request: Request, call_next):  # type: ignore[no-untyped-def]
        clear_active_tenant_context()
        try:
            return await call_next(request)
        finally:
            clear_active_tenant_context()

    application.add_middleware(RateLimitMiddleware, settings=cfg)

    cors_origins = cfg.parsed_cors_origins
    if cors_origins:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Demo-Bootstrap-Key", "X-CareLoop-Fault"],
        )

    application.include_router(health_router)
    application.include_router(api_v1_router)
    return application


app = create_app()
