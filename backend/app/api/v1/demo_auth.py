"""Development/test-only synthetic demo token issuer endpoint."""

from __future__ import annotations

import hmac

from fastapi import APIRouter, Depends, Header, status
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.auth import (
    AuthContext,
    create_synthetic_demo_token,
    get_current_auth_context,
)
from app.core.config import Settings, get_settings
from app.core.exceptions import DatabaseUnavailableError, UnauthenticatedError
from app.db.exceptions import sanitize_db_error
from app.db.session import get_db_session_factory
from app.models import Hospital, Patient, StaffProfile
from app.schemas.auth import AuthMeResponse, DemoTokenRequest, DemoTokenResponse
from app.schemas.patient import normalize_phone

router = APIRouter(prefix="/api/v1/auth", tags=["Authentication"])


@router.get(
    "/me",
    response_model=AuthMeResponse,
    status_code=status.HTTP_200_OK,
    summary="Return server-verified hospital and actor identity from PostgreSQL",
)
def get_authenticated_me(
    auth: AuthContext = Depends(get_current_auth_context),
) -> AuthMeResponse:
    return AuthMeResponse(
        hospital_id=auth.hospital_id,
        actor_type=auth.actor_type,
        actor_id=auth.actor_id,
        role=auth.role,
        auth_mode=auth.auth_mode,
    )


@router.post(
    "/demo-token",
    response_model=DemoTokenResponse,
    status_code=status.HTTP_200_OK,
    summary="Mint a synthetic demo token (strictly disabled outside development/test)",
)
def issue_demo_token(
    payload: DemoTokenRequest,
    demo_bootstrap_key: str | None = Header(default=None, alias="X-Demo-Bootstrap-Key"),
    settings: Settings = Depends(get_settings),
    session_factory: sessionmaker[Session] = Depends(get_db_session_factory),
) -> DemoTokenResponse:
    if not settings.is_demo_auth_active:
        raise UnauthenticatedError(
            "Synthetic demo authentication is disabled outside development and test."
        )
    expected_key = settings.demo_auth_bootstrap_key.get_secret_value()
    if not demo_bootstrap_key or not hmac.compare_digest(
        demo_bootstrap_key.strip(), expected_key
    ):
        raise UnauthenticatedError("Invalid or missing demo bootstrap key.")

    try:
        with session_factory() as session:
            hospital = session.execute(
                select(Hospital).where(
                    Hospital.code == payload.hospital_code.strip(),
                    Hospital.is_active.is_(True),
                )
            ).scalar_one_or_none()
            if hospital is None:
                raise UnauthenticatedError("Hospital code not found or inactive.")

            if payload.actor_type == "STAFF":
                staff = session.execute(
                    select(StaffProfile).where(
                        StaffProfile.hospital_id == hospital.id,
                        StaffProfile.staff_code == payload.staff_code.strip(),  # type: ignore[union-attr]
                        StaffProfile.is_active.is_(True),
                    )
                ).scalar_one_or_none()
                if staff is None:
                    raise UnauthenticatedError("Staff profile not found or inactive.")
                actor_id = staff.id
                role = staff.role
            else:
                canonical_phone = normalize_phone(payload.phone or "")
                normalized_db_phone = func.regexp_replace(
                    Patient.phone, "[^0-9+]", "", "g"
                )
                patient = session.execute(
                    select(Patient).where(
                        Patient.hospital_id == hospital.id,
                        Patient.mrn == payload.mrn.strip(),  # type: ignore[union-attr]
                        normalized_db_phone == canonical_phone,
                        Patient.is_active.is_(True),
                    )
                ).scalar_one_or_none()
                if patient is None:
                    raise UnauthenticatedError("Matching synthetic patient not found.")
                actor_id = patient.id
                role = "PATIENT"

            token = create_synthetic_demo_token(
                settings,
                hospital_id=hospital.id,
                actor_type=payload.actor_type,
                actor_id=actor_id,
            )
            return DemoTokenResponse(
                access_token=token,
                expires_in_seconds=settings.demo_auth_token_ttl_seconds,
                hospital_id=hospital.id,
                actor_type=payload.actor_type,
                actor_id=actor_id,
                role=role,
                notice=(
                    "Synthetic demo token for local development/testing only; "
                    "disabled in staging and production."
                ),
            )
    except UnauthenticatedError:
        raise
    except ValueError as exc:
        raise UnauthenticatedError(str(exc)) from exc
    except SQLAlchemyError as exc:
        raise DatabaseUnavailableError(
            f"Database unavailable during demo authentication ({sanitize_db_error(exc).split(':')[0]})."
        ) from exc
