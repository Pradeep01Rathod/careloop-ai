"""Unit tests for database configuration, URL normalization, pooling, and error hygiene."""

import pytest

from app.core.config import Settings
from app.db.exceptions import DatabaseNotConfiguredError, sanitize_db_error
from app.db.session import create_db_engine, normalize_database_url, probe_database_readiness


def test_normalize_database_url_converts_postgres_schemes() -> None:
    assert (
        normalize_database_url("postgres://u:p@host:5432/db")
        == "postgresql+psycopg://u:p@host:5432/db"
    )
    assert (
        normalize_database_url("postgresql://u:p@host:5432/db?sslmode=require")
        == "postgresql+psycopg://u:p@host:5432/db?sslmode=require"
    )
    assert (
        normalize_database_url("postgresql+psycopg://u:p@host:5432/db")
        == "postgresql+psycopg://u:p@host:5432/db"
    )


def test_create_db_engine_requires_database_url() -> None:
    cfg = Settings(_env_file=None, database_url=None)
    with pytest.raises(DatabaseNotConfiguredError):
        create_db_engine(cfg)


def test_create_db_engine_applies_conservative_pooling() -> None:
    cfg = Settings(
        _env_file=None,
        database_url="postgresql+psycopg://u:p@127.0.0.1:5432/careloop",
        db_pool_size=3,
        db_max_overflow=2,
        db_pool_timeout_seconds=7,
    )
    engine = create_db_engine(cfg)
    try:
        assert engine.pool.size() == 3
        assert engine.pool._max_overflow == 2  # noqa: SLF001
        assert engine.pool._pre_ping is True  # noqa: SLF001
    finally:
        engine.dispose()


def test_sanitize_db_error_redacts_embedded_credentials() -> None:
    exc = RuntimeError(
        "failed to connect to postgresql+psycopg://admin_user:TopSecretPass99@db.example.com:5432/postgres"
    )
    cleaned = sanitize_db_error(exc)
    assert "TopSecretPass99" not in cleaned
    assert "admin_user" not in cleaned
    assert "***:***@" in cleaned


def test_probe_database_readiness_handles_unconfigured_safely() -> None:
    cfg = Settings(_env_file=None, database_url=None)
    state, detail = probe_database_readiness(cfg)
    assert state == "not_configured"
    assert "not configured" in detail.lower()
