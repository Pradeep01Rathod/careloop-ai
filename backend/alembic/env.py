"""Alembic migration environment for CareLoop AI."""

from logging.config import fileConfig
import os
import re

from alembic import context
from sqlalchemy import create_engine, pool, text

from app.core.config import get_settings
from app.db.base import Base
from app.db.session import normalize_database_url
import app.models  # noqa: F401  # Register all ORM models on Base.metadata

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

_SCHEMA_NAME_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")


def _get_target_schema() -> str:
    x_args = context.get_x_argument(as_dictionary=True)
    schema = x_args.get("schema") or os.getenv("CARELOOP_DB_SCHEMA") or "public"
    if not _SCHEMA_NAME_RE.match(schema):
        raise ValueError(f"Invalid PostgreSQL schema name: {schema!r}")
    return schema


def _get_database_url() -> str:
    override_url = config.get_main_option("sqlalchemy.url")
    if override_url:
        return normalize_database_url(override_url)
    settings = get_settings()
    if not settings.is_database_configured or settings.database_url is None:
        raise RuntimeError("DATABASE_URL is not configured for Alembic migrations.")
    return normalize_database_url(settings.database_url.get_secret_value())


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode."""
    url = _get_database_url()
    target_schema = _get_target_schema()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        version_table_schema=target_schema,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""
    url = _get_database_url()
    target_schema = _get_target_schema()

    connectable = create_engine(
        url,
        poolclass=pool.NullPool,
        connect_args={"connect_timeout": 10},
    )

    with connectable.connect() as connection:
        # Ensure target schema is first in search_path while retaining access to
        # extensions (pgvector on Supabase) and public.
        if target_schema == "public":
            connection.execute(text("SET search_path TO public, extensions"))
        else:
            connection.execute(
                text(f'SET search_path TO "{target_schema}", extensions, public')
            )
        connection.commit()

        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            version_table_schema=target_schema,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
