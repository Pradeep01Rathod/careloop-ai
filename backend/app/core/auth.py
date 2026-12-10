"""Explicit authorization context, Supabase Auth JWT verification, and dev demo auth.

IMPORTANT SECURITY BOUNDARY:
- Private API routes fail closed with HTTP 401 when unauthenticated.
- In development/test (`settings.is_demo_auth_active`), `demo_v1` HMAC bearer tokens
  are accepted for synthetic testing. Outside development/test, `demo_v1` is strictly rejected.
- Supabase Auth JWTs (`HS256` via `SUPABASE_JWT_SECRET` or asymmetric `RS256`/`ES256`
  via `{SUPABASE_URL}/auth/v1/.well-known/jwks.json`) verify signature, `iss`, `aud`,
  and `exp` via PyJWT, never accepting `alg=none` or client-supplied role headers.
- Every authenticated request re-verifies the hospital and actor in PostgreSQL,
  derives permissions strictly server-side, and binds transaction-local RLS context.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime
import hashlib
import hmac
import json
import re
import time
from typing import Any, Literal
import uuid

from fastapi import Depends, Header
import httpx
from starlette.concurrency import run_in_threadpool
import jwt
from jwt import InvalidTokenError, PyJWKClient
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.exceptions import (
    DatabaseUnavailableError,
    UnauthenticatedError,
    UnauthorizedError,
)
from app.core.http_pool import get_shared_sync_http_client
from app.db.exceptions import sanitize_db_error
from app.db.session import (
    clear_active_tenant_context,
    get_db_session_factory,
    set_active_tenant_context,
)
from app.models import Hospital, Patient, StaffProfile

ActorType = Literal["STAFF", "PATIENT"]

_ALLOWED_JWT_ALGS: frozenset[str] = frozenset({"HS256", "RS256", "ES256", "EdDSA"})
_JWKS_CLIENTS: dict[tuple[str, int, float], PyJWKClient] = {}
_PHONE_CLEAN_RE = re.compile(r"[^0-9+]")

_STAFF_ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "RECEPTIONIST": frozenset(
        {
            "patients:register",
            "patients:identify",
            "appointments:create",
            "appointments:read",
            "appointments:reschedule",
            "appointments:cancel",
            "recovery:read",
            "recovery:retry",
            "handoff:read",
            "handoff:manage",
            "fault_injection:trigger",
        }
    ),
    "COORDINATOR": frozenset(
        {
            "patients:register",
            "patients:identify",
            "appointments:create",
            "appointments:read",
            "appointments:reschedule",
            "appointments:cancel",
            "recovery:read",
            "recovery:retry",
            "handoff:read",
            "handoff:manage",
            "handoff:escalate",
            "fault_injection:trigger",
        }
    ),
    "SUPERVISOR": frozenset(
        {
            "patients:register",
            "patients:identify",
            "appointments:create",
            "appointments:read",
            "appointments:reschedule",
            "appointments:cancel",
            "recovery:read",
            "recovery:retry",
            "handoff:read",
            "handoff:manage",
            "handoff:escalate",
            "fault_injection:trigger",
        }
    ),
    "NURSE_TRIAGE": frozenset(
        {
            "patients:identify",
            "appointments:read",
            "recovery:read",
            "handoff:read",
            "handoff:manage",
        }
    ),
    "BILLING_DESK": frozenset(
        {
            "patients:identify",
            "appointments:read",
            "recovery:read",
            "handoff:read",
            "handoff:manage",
        }
    ),
}

_PATIENT_PERMISSIONS: frozenset[str] = frozenset(
    {
        "patients:identify:self",
        "appointments:create:self",
        "appointments:read:self",
        "appointments:reschedule:self",
        "appointments:cancel:self",
    }
)


@dataclass(frozen=True)
class AuthContext:
    """Server-verified authorization context attached to authenticated requests."""

    hospital_id: uuid.UUID
    actor_type: ActorType
    actor_id: uuid.UUID
    role: str
    permissions: frozenset[str]
    auth_mode: Literal["synthetic_demo", "supabase_jwt"] = "synthetic_demo"

    def has_permission(self, permission: str) -> bool:
        return permission in self.permissions

    def require_hospital(self, target_hospital_id: uuid.UUID) -> None:
        if self.hospital_id != target_hospital_id:
            raise UnauthorizedError(
                "Cross-hospital access is denied for the authenticated actor."
            )

    def require_permission(self, permission: str) -> None:
        if not self.has_permission(permission):
            raise UnauthorizedError(
                f"Actor role '{self.role}' lacks required permission '{permission}'."
            )

    def require_patient_scope(
        self,
        *,
        target_hospital_id: uuid.UUID,
        target_patient_id: uuid.UUID,
        staff_permission: str,
        self_permission: str,
    ) -> None:
        """Enforce hospital isolation plus either authorized staff or owning patient access."""
        self.require_hospital(target_hospital_id)
        if self.actor_type == "STAFF":
            if not self.has_permission(staff_permission):
                raise UnauthorizedError(
                    f"Staff role '{self.role}' is not authorized for this operation."
                )
            return
        if self.actor_type == "PATIENT":
            if not self.has_permission(self_permission) or self.actor_id != target_patient_id:
                raise UnauthorizedError(
                    "Patients may only access or modify their own records."
                )
            return
        raise UnauthorizedError("Unsupported actor type.")


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(encoded: str) -> bytes:
    padding = "=" * (-len(encoded) % 4)
    return base64.urlsafe_b64decode((encoded + padding).encode("ascii"))


def create_synthetic_demo_token(
    settings: Settings,
    *,
    hospital_id: uuid.UUID,
    actor_type: ActorType,
    actor_id: uuid.UUID,
    ttl_seconds: int | None = None,
) -> str:
    """Mint an HMAC-signed synthetic demo token (development/test environments only)."""
    if not settings.is_demo_auth_active:
        raise UnauthenticatedError(
            "Synthetic demo authentication is disabled outside development and test."
        )
    ttl = ttl_seconds or settings.demo_auth_token_ttl_seconds
    payload = {
        "v": 1,
        "mode": "synthetic_demo",
        "hospital_id": str(hospital_id),
        "actor_type": actor_type,
        "actor_id": str(actor_id),
        "exp": int(time.time()) + ttl,
    }
    payload_b64 = _b64url_encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    secret = settings.demo_auth_secret.get_secret_value().encode("utf-8")
    sig = hmac.new(secret, payload_b64.encode("ascii"), hashlib.sha256).digest()
    return f"demo_v1.{payload_b64}.{_b64url_encode(sig)}"


def verify_synthetic_demo_token(token: str, settings: Settings) -> dict[str, object]:
    """Verify signature, version, and expiry of a synthetic demo bearer token."""
    if not settings.is_demo_auth_active:
        raise UnauthenticatedError(
            "Authentication provider is not configured for this environment."
        )
    parts = token.split(".")
    if len(parts) != 3 or parts[0] != "demo_v1":
        raise UnauthenticatedError("Invalid authentication token format.")
    _, payload_b64, sig_b64 = parts
    try:
        secret = settings.demo_auth_secret.get_secret_value().encode("utf-8")
        expected_sig = hmac.new(
            secret, payload_b64.encode("ascii"), hashlib.sha256
        ).digest()
        provided_sig = _b64url_decode(sig_b64)
        if not hmac.compare_digest(expected_sig, provided_sig):
            raise UnauthenticatedError("Invalid authentication token signature.")
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    except UnauthenticatedError:
        raise
    except Exception as exc:
        raise UnauthenticatedError("Malformed authentication token.") from exc

    if not isinstance(payload, dict) or payload.get("mode") != "synthetic_demo":
        raise UnauthenticatedError("Unsupported authentication token mode.")
    exp = payload.get("exp")
    if not isinstance(exp, int) or exp < int(time.time()):
        raise UnauthenticatedError("Authentication token has expired.")
    return payload


def _get_jwks_client(
    supabase_url: str,
    ttl_seconds: int,
    timeout_seconds: float = 5.0,
) -> PyJWKClient:
    jwks_url = f"{supabase_url.rstrip('/')}/auth/v1/.well-known/jwks.json"
    cache_key = (jwks_url, ttl_seconds, timeout_seconds)
    cached = _JWKS_CLIENTS.get(cache_key)
    if cached is None:
        cached = PyJWKClient(
            jwks_url,
            cache_keys=True,
            lifespan=ttl_seconds,
            timeout=timeout_seconds,
        )
        _JWKS_CLIENTS[cache_key] = cached
    return cached


def verify_supabase_jwt(token: str, settings: Settings) -> dict[str, Any]:
    """Cryptographically verify Supabase Auth JWT signature, issuer, audience, and expiry."""
    if not settings.is_supabase_auth_configured:
        raise UnauthenticatedError(
            "Authentication provider is not configured for this environment."
        )

    try:
        header = jwt.get_unverified_header(token)
    except InvalidTokenError as exc:
        raise UnauthenticatedError("Malformed JWT header.") from exc

    alg = str(header.get("alg") or "")
    if alg not in _ALLOWED_JWT_ALGS:
        raise UnauthenticatedError("Unsupported JWT signing algorithm.")

    expected_issuer = (
        f"{settings.supabase_url.rstrip('/')}/auth/v1"
        if settings.supabase_url
        else None
    )

    try:
        if alg == "HS256":
            if settings.supabase_jwt_secret is None:
                raise UnauthenticatedError(
                    "HS256 token rejected because SUPABASE_JWT_SECRET is not configured."
                )
            key: Any = settings.supabase_jwt_secret.get_secret_value()
        else:
            if not settings.supabase_url:
                raise UnauthenticatedError(
                    "Asymmetric JWT rejected because SUPABASE_URL is not configured."
                )
            jwk_client = _get_jwks_client(
                settings.supabase_url,
                settings.supabase_jwks_ttl_seconds,
                settings.supabase_auth_timeout_seconds,
            )
            key = jwk_client.get_signing_key_from_jwt(token).key

        claims: dict[str, Any] = jwt.decode(
            token,
            key=key,
            algorithms=[alg],
            audience=settings.supabase_jwt_audience,
            issuer=expected_issuer,
            options={"require": ["exp", "sub"]},
        )
    except UnauthenticatedError:
        raise
    except InvalidTokenError as exc:
        raise UnauthenticatedError("Invalid or expired authentication token.") from exc
    except Exception as exc:
        raise UnauthenticatedError("Unable to verify authentication token.") from exc

    try:
        uuid.UUID(str(claims.get("sub")))
    except Exception as exc:
        raise UnauthenticatedError("Authentication token subject must be a valid UUID.") from exc

    return claims


def _resolve_actor_context(
    session: Session,
    *,
    hospital_id: uuid.UUID,
    actor_type: ActorType,
    actor_id: uuid.UUID,
    auth_mode: Literal["synthetic_demo", "supabase_jwt"] = "synthetic_demo",
) -> AuthContext:
    """Verify hospital and actor against PostgreSQL and derive permissions server-side."""
    hospital = session.execute(
        select(Hospital).where(Hospital.id == hospital_id, Hospital.is_active.is_(True))
    ).scalar_one_or_none()
    if hospital is None:
        raise UnauthenticatedError("Authenticated hospital is unknown or inactive.")

    if actor_type == "STAFF":
        staff = session.execute(
            select(StaffProfile).where(
                StaffProfile.id == actor_id,
                StaffProfile.hospital_id == hospital_id,
                StaffProfile.is_active.is_(True),
            )
        ).scalar_one_or_none()
        if staff is None:
            raise UnauthenticatedError("Authenticated staff profile is unknown or inactive.")
        perms = _STAFF_ROLE_PERMISSIONS.get(staff.role, frozenset())
        return AuthContext(
            hospital_id=hospital_id,
            actor_type="STAFF",
            actor_id=staff.id,
            role=staff.role,
            permissions=perms,
            auth_mode=auth_mode,
        )

    if actor_type == "PATIENT":
        patient = session.execute(
            select(Patient).where(
                Patient.id == actor_id,
                Patient.hospital_id == hospital_id,
                Patient.is_active.is_(True),
            )
        ).scalar_one_or_none()
        if patient is None:
            raise UnauthenticatedError("Authenticated patient record is unknown or inactive.")
        return AuthContext(
            hospital_id=hospital_id,
            actor_type="PATIENT",
            actor_id=patient.id,
            role="PATIENT",
            permissions=_PATIENT_PERMISSIONS,
            auth_mode=auth_mode,
        )

    raise UnauthenticatedError("Unsupported actor type in authentication token.")


def _extract_verified_claim(
    claims: dict[str, Any],
    field: str,
    verified_field: str,
) -> tuple[str | None, bool]:
    """Extract a top-level claim and verify confirmation strictly from top-level JWT claims."""
    raw = claims.get(field)
    cleaned = raw.strip() if isinstance(raw, str) and raw.strip() else None
    if cleaned is None:
        return None, False
    return cleaned, (claims.get(verified_field) is True)


def _is_confirmed_timestamp(value: Any) -> bool:
    """Validate that an authoritative confirmation field holds a non-empty ISO timestamp."""
    if not isinstance(value, str):
        return False
    cleaned = value.strip()
    if not cleaned:
        return False
    try:
        datetime.fromisoformat(cleaned)
    except ValueError:
        return False
    return True


def _normalize_phone_claim(raw: Any) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    cleaned = _PHONE_CLEAN_RE.sub("", raw.strip())
    return cleaned or None


def _fetch_supabase_auth_user(*, token: str, settings: Settings) -> dict[str, Any]:
    """Fetch the authoritative Auth user record from Supabase GoTrue GET /auth/v1/user."""
    if not settings.supabase_url or not settings.supabase_url.strip():
        raise UnauthenticatedError(
            "Authoritative Supabase Auth verification requires SUPABASE_URL."
        )
    if (
        settings.supabase_anon_key is None
        or not settings.supabase_anon_key.get_secret_value().strip()
    ):
        raise UnauthenticatedError(
            "Authoritative Supabase Auth verification requires SUPABASE_ANON_KEY."
        )

    user_url = f"{settings.supabase_url.rstrip('/')}/auth/v1/user"
    timeout_seconds = settings.supabase_auth_timeout_seconds
    client = get_shared_sync_http_client(timeout_seconds=timeout_seconds)
    headers = {
        "Authorization": f"Bearer {token}",
        "apikey": settings.supabase_anon_key.get_secret_value().strip(),
        "Accept": "application/json",
    }
    try:
        response = client.get(
            user_url,
            headers=headers,
            timeout=httpx.Timeout(timeout_seconds, connect=min(3.0, timeout_seconds)),
            follow_redirects=False,
        )
    except httpx.HTTPError as exc:
        raise UnauthenticatedError(
            "Authoritative Supabase Auth verification service is unavailable."
        ) from exc

    if response.status_code != 200:
        raise UnauthenticatedError(
            "Authenticated user could not be verified with Supabase Auth."
        )

    try:
        payload = response.json()
    except ValueError as exc:
        raise UnauthenticatedError(
            "Invalid response payload from Supabase Auth verification."
        ) from exc

    if not isinstance(payload, dict):
        raise UnauthenticatedError(
            "Malformed user payload from Supabase Auth verification."
        )
    return payload


def _resolve_supabase_actor_context(
    session: Session,
    *,
    claims: dict[str, Any],
    access_token: str | None = None,
    settings: Settings | None = None,
) -> AuthContext:
    """Map a verified Supabase JWT strictly server-side via SECURITY DEFINER resolver."""
    sub_uuid = uuid.UUID(str(claims["sub"]))
    app_meta = claims.get("app_metadata")
    app_metadata: dict[str, Any] = app_meta if isinstance(app_meta, dict) else {}

    hospital_id_claim: uuid.UUID | None = None
    if app_metadata.get("hospital_id") is not None and str(app_metadata.get("hospital_id")).strip():
        try:
            hospital_id_claim = uuid.UUID(str(app_metadata["hospital_id"]).strip())
        except Exception as exc:
            raise UnauthenticatedError(
                "Invalid hospital_id claim in authentication token."
            ) from exc

    hospital_code_raw = app_metadata.get("hospital_code")
    hospital_code_claim = (
        hospital_code_raw.strip()
        if isinstance(hospital_code_raw, str) and hospital_code_raw.strip()
        else None
    )
    staff_code_raw = app_metadata.get("staff_code")
    staff_code_claim = (
        staff_code_raw.strip()
        if isinstance(staff_code_raw, str) and staff_code_raw.strip()
        else None
    )
    patient_mrn_raw = app_metadata.get("patient_mrn")
    patient_mrn_claim = (
        patient_mrn_raw.strip()
        if isinstance(patient_mrn_raw, str) and patient_mrn_raw.strip()
        else None
    )

    # Never consult user_metadata for confirmation, identity, hospital membership, or roles.
    email_claim, email_verified = _extract_verified_claim(
        claims, "email", "email_verified"
    )
    phone_claim_raw, phone_verified = _extract_verified_claim(
        claims, "phone", "phone_verified"
    )
    phone_claim = _normalize_phone_claim(phone_claim_raw)
    if phone_claim is None:
        phone_verified = False

    if email_claim is not None and claims.get("email_verified") is False:
        raise UnauthenticatedError("Authenticated email is unverified.")
    if phone_claim is not None and claims.get("phone_verified") is False:
        raise UnauthenticatedError("Authenticated phone is unverified.")

    needs_email_confirm = email_claim is not None and not email_verified
    needs_phone_confirm = phone_claim is not None and not phone_verified
    if needs_email_confirm or needs_phone_confirm:
        if not access_token or settings is None:
            raise UnauthenticatedError(
                "Authoritative Auth confirmation lookup is required."
            )
        auth_user = _fetch_supabase_auth_user(token=access_token, settings=settings)

        try:
            auth_user_id = uuid.UUID(str(auth_user.get("id")))
        except Exception as exc:
            raise UnauthenticatedError(
                "Authoritative Auth user response is missing a valid user ID."
            ) from exc
        if auth_user_id != sub_uuid:
            raise UnauthenticatedError(
                "Authenticated token subject does not match Auth user record."
            )

        if email_claim is not None:
            auth_email_raw = auth_user.get("email")
            auth_email = (
                auth_email_raw.strip().lower()
                if isinstance(auth_email_raw, str) and auth_email_raw.strip()
                else None
            )
            if auth_email is None or auth_email != email_claim.strip().lower():
                raise UnauthenticatedError(
                    "Authenticated email does not match Auth user record."
                )
            if needs_email_confirm:
                if not _is_confirmed_timestamp(auth_user.get("email_confirmed_at")):
                    raise UnauthenticatedError(
                        "Authenticated user email is not confirmed."
                    )
                email_verified = True

        if phone_claim is not None:
            auth_phone = _normalize_phone_claim(auth_user.get("phone"))
            if auth_phone is None or auth_phone != phone_claim:
                raise UnauthenticatedError(
                    "Authenticated phone does not match Auth user record."
                )
            if needs_phone_confirm:
                if not _is_confirmed_timestamp(auth_user.get("phone_confirmed_at")):
                    raise UnauthenticatedError(
                        "Authenticated user phone is not confirmed."
                    )
                phone_verified = True

    rows = session.execute(
        text(
            "SELECT hospital_id, actor_type, actor_id, actor_role "
            "FROM careloop_resolve_supabase_actor("
            "  CAST(:p_sub AS uuid), "
            "  CAST(:p_hospital_id AS uuid), "
            "  CAST(:p_hospital_code AS text), "
            "  CAST(:p_email AS text), "
            "  CAST(:p_email_verified AS boolean), "
            "  CAST(:p_phone AS text), "
            "  CAST(:p_phone_verified AS boolean), "
            "  CAST(:p_staff_code AS text), "
            "  CAST(:p_patient_mrn AS text)"
            ")"
        ),
        {
            "p_sub": str(sub_uuid),
            "p_hospital_id": str(hospital_id_claim) if hospital_id_claim else None,
            "p_hospital_code": hospital_code_claim,
            "p_email": email_claim,
            "p_email_verified": email_verified,
            "p_phone": phone_claim,
            "p_phone_verified": phone_verified,
            "p_staff_code": staff_code_claim,
            "p_patient_mrn": patient_mrn_claim,
        },
    ).all()

    if len(rows) != 1:
        raise UnauthenticatedError(
            "Authenticated subject is unlinked, inactive, ambiguous, or mismatched."
        )

    resolved_hospital_id, resolved_actor_type, resolved_actor_id, resolved_role = rows[0]
    if isinstance(resolved_hospital_id, str):
        resolved_hospital_id = uuid.UUID(resolved_hospital_id)
    if isinstance(resolved_actor_id, str):
        resolved_actor_id = uuid.UUID(resolved_actor_id)

    if resolved_actor_type == "STAFF":
        perms = _STAFF_ROLE_PERMISSIONS.get(str(resolved_role))
        if not perms:
            raise UnauthenticatedError("Resolved staff role is not authorized.")
        return AuthContext(
            hospital_id=resolved_hospital_id,
            actor_type="STAFF",
            actor_id=resolved_actor_id,
            role=str(resolved_role),
            permissions=perms,
            auth_mode="supabase_jwt",
        )

    if resolved_actor_type == "PATIENT":
        return AuthContext(
            hospital_id=resolved_hospital_id,
            actor_type="PATIENT",
            actor_id=resolved_actor_id,
            role="PATIENT",
            permissions=_PATIENT_PERMISSIONS,
            auth_mode="supabase_jwt",
        )

    raise UnauthenticatedError("Unsupported resolved actor type.")


def resolve_auth_context_from_token(
    token: str,
    *,
    settings: Settings,
    session_factory: sessionmaker[Session],
) -> AuthContext:
    """Resolve and validate either a dev demo_v1 token or a Supabase Auth JWT."""
    clear_active_tenant_context()
    cleaned = token.strip()
    if cleaned.startswith("demo_v1."):
        claims = verify_synthetic_demo_token(cleaned, settings)
        try:
            hospital_id = uuid.UUID(str(claims.get("hospital_id")))
            actor_id = uuid.UUID(str(claims.get("actor_id")))
            actor_type_raw = str(claims.get("actor_type"))
            if actor_type_raw not in ("STAFF", "PATIENT"):
                raise ValueError("invalid actor_type")
            actor_type: ActorType = actor_type_raw  # type: ignore[assignment]
        except Exception as exc:
            raise UnauthenticatedError("Invalid actor claims in authentication token.") from exc

        set_active_tenant_context(
            hospital_id=hospital_id, actor_type=actor_type, actor_id=actor_id
        )
        try:
            with session_factory() as session:
                ctx = _resolve_actor_context(
                    session,
                    hospital_id=hospital_id,
                    actor_type=actor_type,
                    actor_id=actor_id,
                    auth_mode="synthetic_demo",
                )
        except UnauthenticatedError:
            clear_active_tenant_context()
            raise
        except SQLAlchemyError as exc:
            clear_active_tenant_context()
            raise DatabaseUnavailableError(
                f"Database unavailable while verifying authentication context ({sanitize_db_error(exc).split(':')[0]})."
            ) from exc
        set_active_tenant_context(
            hospital_id=ctx.hospital_id, actor_type=ctx.actor_type, actor_id=ctx.actor_id
        )
        return ctx

    claims_jwt = verify_supabase_jwt(cleaned, settings)
    try:
        with session_factory() as session:
            ctx = _resolve_supabase_actor_context(
                session,
                claims=claims_jwt,
                access_token=cleaned,
                settings=settings,
            )
    except UnauthenticatedError:
        clear_active_tenant_context()
        raise
    except SQLAlchemyError as exc:
        clear_active_tenant_context()
        raise DatabaseUnavailableError(
            f"Database unavailable while verifying Supabase Auth context ({sanitize_db_error(exc).split(':')[0]})."
        ) from exc

    set_active_tenant_context(
        hospital_id=ctx.hospital_id, actor_type=ctx.actor_type, actor_id=ctx.actor_id
    )
    return ctx


async def get_current_auth_context(
    authorization: str | None = Header(default=None),
    settings: Settings = Depends(get_settings),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> AuthContext:
    """Fail-closed FastAPI dependency resolving the verified AuthContext."""
    clear_active_tenant_context()
    if not authorization:
        raise UnauthenticatedError("Missing Authorization header.")
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise UnauthenticatedError("Authorization header must use Bearer token format.")

    ctx = await run_in_threadpool(
        resolve_auth_context_from_token,
        token.strip(),
        settings=settings,
        session_factory=session_factory,
    )
    # Bind tenant context in the request's asyncio ContextVar (survives threadpool boundaries)
    set_active_tenant_context(
        hospital_id=ctx.hospital_id,
        actor_type=ctx.actor_type,
        actor_id=ctx.actor_id,
    )
    return ctx
