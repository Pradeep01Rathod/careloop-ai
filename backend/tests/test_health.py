"""Tests for system health, Phase 2 honest readiness, and settings safety."""

from fastapi.testclient import TestClient
import pytest

from app.core.config import Settings, get_settings
from app.main import create_app


def test_health_endpoint_returns_ok() -> None:
    """GET /health should return HTTP 200 and service metadata."""
    client = TestClient(create_app())
    response = client.get("/health")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["service"] == "CareLoop AI"
    assert payload["version"] == "0.1.0"
    assert payload["environment"] in {"development", "test", "staging", "production"}
    assert "timestamp" in payload


def test_readiness_endpoint_does_not_pretend_dependencies_connected() -> None:
    """GET /ready must report not_ready and not_configured when keys are absent."""
    test_settings = Settings(
        _env_file=None,
        app_env="test",
        database_url=None,
        supabase_url=None,
        supabase_anon_key=None,
        supabase_service_role_key=None,
        openai_api_key=None,
        smallest_api_key=None,
    )
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: test_settings
    client = TestClient(app)

    response = client.get("/ready")

    assert response.status_code == 503
    payload = response.json()
    assert payload["status"] == "not_ready"
    assert payload["ready"] is False
    assert payload["database_ready"] is False
    assert payload["checks"] == {
        "database": "not_configured",
        "supabase": "not_configured",
        "openai": "not_configured",
        "smallest_ai": "not_configured",
    }


def test_readiness_probes_db_and_never_marks_ai_keys_as_verified() -> None:
    """Unreachable DB reports error; AI/Supabase keys stay configured_unverified."""
    test_settings = Settings(
        _env_file=None,
        app_env="test",
        database_url="postgresql+psycopg://user:supersecret@127.0.0.1:59999/careloop",
        db_connect_timeout_seconds=1,
        supabase_url="https://example.supabase.co",
        supabase_anon_key="anon-placeholder",
        openai_api_key="openai-placeholder",
        smallest_api_key="smallest-placeholder",
    )
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: test_settings
    client = TestClient(app)

    response = client.get("/ready")

    assert response.status_code == 503
    payload = response.json()
    assert payload["status"] == "not_ready"
    assert payload["ready"] is False
    assert payload["database_ready"] is False
    assert payload["checks"] == {
        "database": "error",
        "supabase": "configured_unverified",
        "openai": "configured_unverified",
        "smallest_ai": "configured_unverified",
    }
    raw_body = response.text
    assert "openai-placeholder" not in raw_body
    assert "smallest-placeholder" not in raw_body
    assert "anon-placeholder" not in raw_body
    assert "supersecret" not in raw_body


def test_readiness_with_live_database_keeps_overall_readiness_separate() -> None:
    """When live PostgreSQL SELECT 1 succeeds, DB is connected while overall ready remains False."""
    settings = get_settings()
    if not settings.is_database_configured:
        pytest.skip("DATABASE_URL is not configured in environment.")

    client = TestClient(create_app())
    response = client.get("/ready")
    payload = response.json()

    if payload["checks"]["database"] == "error":
        pytest.skip("Live PostgreSQL unreachable from current sandbox/network environment.")

    assert response.status_code == 503
    assert payload["database_ready"] is True
    assert payload["checks"]["database"] == "connected"
    assert payload["ready"] is False
    assert payload["status"] == "not_ready"
    assert payload["checks"]["openai"] in {"configured_unverified", "not_configured"}
    assert payload["checks"]["smallest_ai"] in {"configured_unverified", "not_configured"}


def test_openapi_docs_and_schema_available() -> None:
    """Swagger UI and OpenAPI JSON schema should be served cleanly."""
    client = TestClient(create_app())

    docs_response = client.get("/docs")
    assert docs_response.status_code == 200

    schema_response = client.get("/openapi.json")
    assert schema_response.status_code == 200
    schema = schema_response.json()
    assert "/health" in schema["paths"]
    assert "/ready" in schema["paths"]
