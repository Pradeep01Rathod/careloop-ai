"""Application settings loaded safely from environment variables."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_BACKEND_DIR = Path(__file__).resolve().parents[2]
_DEFAULT_ENV_FILE = _BACKEND_DIR / ".env"


def _has_secret(value: SecretStr | None) -> bool:
    """Return True if a SecretStr holds a non-empty value."""
    return value is not None and bool(value.get_secret_value().strip())


def _has_text(value: str | None) -> bool:
    """Return True if an optional string holds a non-empty value."""
    return value is not None and bool(value.strip())


class Settings(BaseSettings):
    """Typed runtime settings for CareLoop AI backend.

    Secrets use SecretStr so values are masked in reprs and logs.
    """

    model_config = SettingsConfigDict(
        env_file=str(_DEFAULT_ENV_FILE),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "CareLoop AI"
    app_version: str = "0.1.0"
    app_env: Literal["development", "test", "staging", "production"] = "development"

    # Database & Supabase
    database_url: SecretStr | None = None
    db_pool_size: int = Field(default=5, ge=1, le=20)
    db_max_overflow: int = Field(default=5, ge=0, le=20)
    db_pool_timeout_seconds: int = Field(default=10, ge=1, le=60)
    db_pool_recycle_seconds: int = Field(default=1800, ge=60, le=7200)
    db_connect_timeout_seconds: int = Field(default=5, ge=1, le=30)
    db_echo: bool = False
    supabase_url: str | None = None
    supabase_anon_key: SecretStr | None = None
    supabase_service_role_key: SecretStr | None = None
    supabase_jwt_secret: SecretStr | None = None
    supabase_jwt_audience: str = "authenticated"
    supabase_jwks_ttl_seconds: int = Field(default=3600, ge=60, le=86400)
    supabase_auth_timeout_seconds: float = Field(default=5.0, ge=0.5, le=30.0)

    # Deployment CORS & Request Limits (comma-separated origins in CORS_ALLOWED_ORIGINS)
    cors_allowed_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    rate_limit_enabled: bool = True
    rate_limit_requests_per_minute: int = Field(default=120, ge=1, le=5000)
    rate_limit_voice_per_minute: int = Field(default=30, ge=1, le=500)

    # OpenAI
    openai_api_key: SecretStr | None = None
    openai_model: str = "gpt-5-nano"
    openai_reasoning_effort: str = "minimal"
    openai_max_completion_tokens: int = Field(default=512, ge=1, le=4096)
    openai_timeout_seconds: float = Field(default=20.0, ge=1.0, le=120.0)
    openai_max_retries: int = Field(default=2, ge=0, le=5)
    openai_readiness_ttl_seconds: int = Field(default=300, ge=30, le=3600)
    embedding_model: str = "text-embedding-3-small"
    embedding_dimensions: int = Field(default=1536, ge=1)
    rag_top_k: int = Field(default=3, ge=1, le=10)
    rag_similarity_threshold: float = Field(default=0.35, ge=0.0, le=1.0)

    # Hospital Emergency Guidance (Synthetic Demo Location: India)
    hospital_emergency_number: str = "112"
    hospital_emergency_desk_label: str = "hospital casualty / emergency desk"

    # Smallest.ai & Voice Pipeline
    smallest_api_key: SecretStr | None = None
    smallest_api_base_url: str = "https://api.smallest.ai/waves/v1"
    smallest_ws_base_url: str = "wss://api.smallest.ai/waves/v1"
    smallest_stt_model: str = "pulse"
    smallest_tts_model: str = "lightning_v3.1_pro"
    smallest_voice_id: str = "meher"
    smallest_tts_sample_rate: int = Field(default=24000, ge=8000, le=48000)
    smallest_tts_output_format: str = "wav"
    smallest_timeout_seconds: float = Field(default=20.0, ge=1.0, le=120.0)
    smallest_readiness_ttl_seconds: int = Field(default=300, ge=30, le=3600)
    voice_max_audio_bytes: int = Field(default=5 * 1024 * 1024, ge=1024, le=25 * 1024 * 1024)
    voice_max_audio_duration_seconds: float = Field(default=60.0, ge=1.0, le=300.0)

    # Synthetic Demo Authentication (strictly isolated to development/test)
    demo_auth_enabled: bool = True
    demo_auth_secret: SecretStr = SecretStr("careloop-synth-demo-hmac-secret-dev-only")
    demo_auth_bootstrap_key: SecretStr = SecretStr("careloop-synth-demo-bootstrap-dev-only")
    demo_auth_token_ttl_seconds: int = Field(default=3600, ge=60, le=86400)

    # Phase 4 Recovery Ledger, Worker & Fault Injection
    recovery_max_retries: int = Field(default=5, ge=1, le=20)
    recovery_base_backoff_seconds: float = Field(default=2.0, ge=0.1, le=60.0)
    recovery_max_backoff_seconds: float = Field(default=60.0, ge=1.0, le=3600.0)
    recovery_lease_seconds: int = Field(default=30, ge=2, le=600)
    recovery_abandoned_threshold_seconds: int = Field(default=15, ge=0, le=3600)
    recovery_poll_interval_seconds: float = Field(default=1.0, ge=0.1, le=60.0)
    recovery_worker_batch_size: int = Field(default=10, ge=1, le=100)
    fault_injection_enabled: bool = True

    @field_validator("app_env", mode="before")
    @classmethod
    def _normalize_app_env(cls, value: str) -> str:
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @property
    def is_database_configured(self) -> bool:
        return _has_secret(self.database_url)

    @property
    def is_supabase_configured(self) -> bool:
        return _has_text(self.supabase_url) and _has_secret(self.supabase_anon_key)

    @property
    def is_supabase_auth_configured(self) -> bool:
        return _has_secret(self.supabase_jwt_secret) or _has_text(self.supabase_url)

    @property
    def parsed_cors_origins(self) -> list[str]:
        origins = [
            item.strip().rstrip("/")
            for item in self.cors_allowed_origins.split(",")
            if item.strip()
        ]
        if self.app_env in {"development", "test"}:
            return origins
        return [o for o in origins if o != "*" and not o.startswith("http://localhost") and not o.startswith("http://127.0.0.1")]

    def validate_production_security(self) -> list[str]:
        """Return security configuration blockers for staging/production startup."""
        issues: list[str] = []
        if not self.is_database_configured:
            issues.append("DATABASE_URL is not configured.")
        if self.app_env in {"staging", "production"}:
            if not self.is_supabase_auth_configured:
                issues.append(
                    "Production authentication requires SUPABASE_URL (JWKS) or SUPABASE_JWT_SECRET."
                )
            if "*" in [item.strip() for item in self.cors_allowed_origins.split(",")]:
                issues.append("Wildcard '*' in CORS_ALLOWED_ORIGINS is forbidden in production.")
            if not self.parsed_cors_origins:
                issues.append("At least one non-localhost HTTPS origin must be configured in CORS_ALLOWED_ORIGINS.")
            if not self.is_demo_auth_active:
                pass
        return issues

    @property
    def is_openai_configured(self) -> bool:
        return _has_secret(self.openai_api_key)

    @property
    def is_smallest_configured(self) -> bool:
        return _has_secret(self.smallest_api_key)

    @property
    def is_demo_auth_active(self) -> bool:
        """Enable synthetic demo auth strictly in development and test environments."""
        return self.demo_auth_enabled and self.app_env in {"development", "test"}

    @property
    def is_fault_injection_active(self) -> bool:
        """Enable reliability fault injection strictly in development and test."""
        return self.fault_injection_enabled and self.app_env in {"development", "test"}


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
