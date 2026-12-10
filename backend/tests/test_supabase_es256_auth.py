"""Focused live-format Supabase ES256 JWT & authoritative /auth/v1/user verification tests."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import threading
import time
from typing import Any
import uuid

from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
import jwt
from jwt.algorithms import ECAlgorithm
import pytest

from app.core.auth import _extract_verified_claim, create_synthetic_demo_token
from app.core.config import Settings, get_settings
from app.db.session import clear_active_tenant_context, get_db_session_factory
from app.main import create_app


class _FakeResult:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[Any, ...]]:
        return list(self._rows)


class _RecordingFakeSession:
    """Minimal SQLAlchemy Session substitute capturing careloop_resolve_supabase_actor calls."""

    def __init__(self, calls: list[dict[str, Any]], actors: dict[str, tuple[Any, ...]]) -> None:
        self._calls = calls
        self._actors = actors

    def __enter__(self) -> "_RecordingFakeSession":
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def execute(self, _stmt: Any, params: dict[str, Any] | None = None) -> _FakeResult:
        params_dict = dict(params or {})
        self._calls.append(params_dict)
        sub = str(params_dict.get("p_sub") or "")
        row = self._actors.get(sub)
        return _FakeResult([row] if row is not None else [])


class _MockSupabaseAuthServer:
    """Ephemeral local HTTP server implementing /.well-known/jwks.json and /auth/v1/user."""

    def __init__(self) -> None:
        self.private_key = ec.generate_private_key(ec.SECP256R1())
        self.kid = f"es256-kid-{uuid.uuid4().hex[:8]}"
        jwk = ECAlgorithm.to_jwk(self.private_key.public_key(), as_dict=True)
        jwk["kid"] = self.kid
        jwk["alg"] = "ES256"
        jwk["use"] = "sig"
        self.jwks_payload = {"keys": [jwk]}

        self.user_status: int = 200
        self.user_body: Any = {}
        self.raw_body_bytes: bytes | None = None
        self.delay_seconds: float = 0.0
        self.extra_headers: dict[str, str] = {}
        self.recorded_user_headers: list[dict[str, str]] = []
        self._lock = threading.Lock()

        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return None

            def do_GET(self) -> None:
                if self.path == "/auth/v1/.well-known/jwks.json":
                    body = json.dumps(outer.jwks_payload).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if self.path == "/auth/v1/user":
                    with outer._lock:
                        outer.recorded_user_headers.append(
                            {k.lower(): v for k, v in self.headers.items()}
                        )
                        delay = outer.delay_seconds
                        status = outer.user_status
                        raw = outer.raw_body_bytes
                        body_obj = outer.user_body
                        extra_hdrs = dict(outer.extra_headers)
                    if delay > 0:
                        time.sleep(delay)
                    body = (
                        raw
                        if raw is not None
                        else json.dumps(body_obj).encode("utf-8")
                    )
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    for hk, hv in extra_hdrs.items():
                        self.send_header(hk, hv)
                    self.end_headers()
                    self.wfile.write(body)
                    return

                self.send_response(404)
                self.end_headers()

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.port = self.httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._thread.start()

    def set_user_response(
        self,
        *,
        status: int = 200,
        body: Any = None,
        raw_bytes: bytes | None = None,
        delay_seconds: float = 0.0,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        with self._lock:
            self.user_status = status
            self.user_body = body if body is not None else {}
            self.raw_body_bytes = raw_bytes
            self.delay_seconds = delay_seconds
            self.extra_headers = extra_headers or {}

    def sign_es256_jwt(self, payload: dict[str, Any]) -> str:
        return jwt.encode(
            payload,
            self.private_key,
            algorithm="ES256",
            headers={"kid": self.kid, "typ": "JWT"},
        )

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self._thread.join(timeout=2.0)


@contextmanager
def _es256_test_harness() -> Iterator[tuple[_MockSupabaseAuthServer, TestClient, list[dict[str, Any]], dict[str, tuple[Any, ...]]]]:
    server = _MockSupabaseAuthServer()
    hosp_id = uuid.uuid4()
    pat_sub = uuid.uuid4()
    pat_actor_id = uuid.uuid4()
    staff_sub = uuid.uuid4()
    staff_actor_id = uuid.uuid4()
    actors: dict[str, Any] = {
        "hospital_id": hosp_id,
        "patient_sub": pat_sub,
        "patient_actor_id": pat_actor_id,
        "staff_sub": staff_sub,
        "staff_actor_id": staff_actor_id,
        "rows": {
            str(pat_sub): (hosp_id, "PATIENT", pat_actor_id, "PATIENT"),
            str(staff_sub): (hosp_id, "STAFF", staff_actor_id, "COORDINATOR"),
        },
    }
    db_calls: list[dict[str, Any]] = []

    def _fake_session_factory() -> _RecordingFakeSession:
        return _RecordingFakeSession(db_calls, actors["rows"])

    settings = Settings(
        _env_file=None,
        app_env="production",
        database_url="postgresql+psycopg://careloop_app:pw@127.0.0.1:5432/careloop",
        supabase_url=server.base_url,
        supabase_anon_key="sb_publishable_synth_key_123",
        supabase_service_role_key=None,
        supabase_jwt_secret=None,
        supabase_auth_timeout_seconds=0.5,
        cors_allowed_origins="https://careloop-ai.vercel.app",
        rate_limit_enabled=False,
    )
    app = create_app(settings)
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_db_session_factory] = lambda: _fake_session_factory

    try:
        with TestClient(app) as client:
            yield server, client, db_calls, actors
    finally:
        clear_active_tenant_context()
        server.close()


def test_es256_live_format_jwt_without_email_verified_succeeds_and_never_logs_secrets(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Real-format ES256 JWT without top-level email_verified resolves via GET /auth/v1/user."""
    caplog.set_level(logging.DEBUG)
    with _es256_test_harness() as (server, client, db_calls, actors):
        iss = f"{server.base_url}/auth/v1"
        now_ts = int(time.time())

        # Patient ES256 token: no top-level email_verified; user_metadata tries to spoof role & false email_verified
        pat_token = server.sign_es256_jwt(
            {
                "sub": str(actors["patient_sub"]),
                "aud": "authenticated",
                "iss": iss,
                "exp": now_ts + 300,
                "email": "aditi.synth@navacare.example",
                "phone": "",
                "app_metadata": {
                    "hospital_code": "NAVACARE-BLR-SYNTH",
                    "patient_mrn": "MRN-SYN-1001",
                },
                "user_metadata": {
                    "role": "SUPERVISOR",
                    "email_verified": False,
                    "hospital_id": str(uuid.uuid4()),
                },
            }
        )
        server.set_user_response(
            status=200,
            body={
                "id": str(actors["patient_sub"]),
                "email": "Aditi.Synth@navacare.example",
                "email_confirmed_at": "2026-12-10T10:00:00.123456Z",
                "phone": "",
                "phone_confirmed_at": None,
            },
        )

        pat_res = client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {pat_token}"},
        )
        assert pat_res.status_code == 200, pat_res.text
        pat_json = pat_res.json()
        assert pat_json == {
            "hospital_id": str(actors["hospital_id"]),
            "actor_type": "PATIENT",
            "actor_id": str(actors["patient_actor_id"]),
            "role": "PATIENT",
            "auth_mode": "supabase_jwt",
        }
        assert len(db_calls) == 1
        assert db_calls[0]["p_email_verified"] is True
        assert db_calls[0]["p_phone"] is None
        assert db_calls[0]["p_phone_verified"] is False

        # Verify Authorization Bearer + publishable apikey headers sent to /auth/v1/user
        assert len(server.recorded_user_headers) == 1
        sent_hdrs = server.recorded_user_headers[0]
        assert sent_hdrs["authorization"] == f"Bearer {pat_token}"
        assert sent_hdrs["apikey"] == "sb_publishable_synth_key_123"

        # Staff ES256 token without top-level email_verified
        staff_token = server.sign_es256_jwt(
            {
                "sub": str(actors["staff_sub"]),
                "aud": "authenticated",
                "iss": iss,
                "exp": now_ts + 300,
                "email": "coordinator.synth@navacare.example",
                "phone": "",
                "app_metadata": {
                    "hospital_code": "NAVACARE-BLR-SYNTH",
                    "staff_code": "STF-SYN-002",
                },
            }
        )
        server.set_user_response(
            status=200,
            body={
                "id": str(actors["staff_sub"]),
                "email": "coordinator.synth@navacare.example",
                "email_confirmed_at": "2026-12-10T10:05:00Z",
                "phone": "",
                "phone_confirmed_at": None,
            },
        )
        staff_res = client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {staff_token}"},
        )
        assert staff_res.status_code == 200, staff_res.text
        assert staff_res.json()["actor_type"] == "STAFF"
        assert staff_res.json()["role"] == "COORDINATOR"
        assert staff_res.json()["auth_mode"] == "supabase_jwt"

        combined_logs = "\n".join(rec.getMessage() for rec in caplog.records)
        assert pat_token not in combined_logs
        assert staff_token not in combined_logs
        assert "sb_publishable_synth_key_123" not in combined_logs


def test_forged_user_metadata_cannot_verify_email_or_escalate() -> None:
    """user_metadata is never trusted; forged user_metadata cannot bypass unconfirmed email."""
    assert _extract_verified_claim(
        {
            "email": "aditi.synth@navacare.example",
            "user_metadata": {"email_verified": True},
        },
        "email",
        "email_verified",
    ) == ("aditi.synth@navacare.example", False)
    assert _extract_verified_claim(
        {"email": "aditi.synth@navacare.example", "email_verified": "true"},
        "email",
        "email_verified",
    ) == ("aditi.synth@navacare.example", False)

    with _es256_test_harness() as (server, client, db_calls, actors):
        iss = f"{server.base_url}/auth/v1"
        now_ts = int(time.time())
        forged_token = server.sign_es256_jwt(
            {
                "sub": str(actors["patient_sub"]),
                "aud": "authenticated",
                "iss": iss,
                "exp": now_ts + 300,
                "email": "aditi.synth@navacare.example",
                "user_metadata": {
                    "email_verified": True,
                    "phone_verified": True,
                    "role": "SUPERVISOR",
                },
            }
        )

        for bad_confirm_val in (None, "", "not-a-timestamp", True):
            server.set_user_response(
                status=200,
                body={
                    "id": str(actors["patient_sub"]),
                    "email": "aditi.synth@navacare.example",
                    "email_confirmed_at": bad_confirm_val,
                    "user_metadata": {"email_verified": True},
                },
            )
            res = client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {forged_token}"},
            )
            assert res.status_code == 401
        assert db_calls == []


def test_mismatched_auth_user_id_email_and_phone_confirmation_checks() -> None:
    """Reject mismatched Auth user IDs, emails, and unconfirmed phone claims."""
    with _es256_test_harness() as (server, client, db_calls, actors):
        iss = f"{server.base_url}/auth/v1"
        now_ts = int(time.time())
        email_tok = server.sign_es256_jwt(
            {
                "sub": str(actors["patient_sub"]),
                "aud": "authenticated",
                "iss": iss,
                "exp": now_ts + 300,
                "email": "aditi.synth@navacare.example",
            }
        )

        # Mismatched Auth user ID
        server.set_user_response(
            status=200,
            body={
                "id": str(uuid.uuid4()),
                "email": "aditi.synth@navacare.example",
                "email_confirmed_at": "2026-12-10T10:00:00Z",
            },
        )
        assert (
            client.get(
                "/api/v1/auth/me", headers={"Authorization": f"Bearer {email_tok}"}
            ).status_code
            == 401
        )

        # Mismatched Auth user email
        server.set_user_response(
            status=200,
            body={
                "id": str(actors["patient_sub"]),
                "email": "attacker@navacare.example",
                "email_confirmed_at": "2026-12-10T10:00:00Z",
            },
        )
        assert (
            client.get(
                "/api/v1/auth/me", headers={"Authorization": f"Bearer {email_tok}"}
            ).status_code
            == 401
        )
        assert db_calls == []

        # Phone present without top-level phone_verified -> must check phone_confirmed_at
        phone_tok = server.sign_es256_jwt(
            {
                "sub": str(actors["patient_sub"]),
                "aud": "authenticated",
                "iss": iss,
                "exp": now_ts + 300,
                "email": "aditi.synth@navacare.example",
                "phone": "+91-98000-10001",
            }
        )
        server.set_user_response(
            status=200,
            body={
                "id": str(actors["patient_sub"]),
                "email": "aditi.synth@navacare.example",
                "email_confirmed_at": "2026-12-10T10:00:00Z",
                "phone": "+919800010001",
                "phone_confirmed_at": None,
            },
        )
        assert (
            client.get(
                "/api/v1/auth/me", headers={"Authorization": f"Bearer {phone_tok}"}
            ).status_code
            == 401
        )

        server.set_user_response(
            status=200,
            body={
                "id": str(actors["patient_sub"]),
                "email": "aditi.synth@navacare.example",
                "email_confirmed_at": "2026-12-10T10:00:00Z",
                "phone": "+919800010001",
                "phone_confirmed_at": "2026-12-10T10:01:00Z",
            },
        )
        ok_phone = client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {phone_tok}"}
        )
        assert ok_phone.status_code == 200
        assert len(db_calls) == 1
        assert db_calls[0]["p_phone"] == "+919800010001"
        assert db_calls[0]["p_phone_verified"] is True


def test_auth_api_failures_missing_anon_key_timeout_and_no_demo_downgrade() -> None:
    """Auth API HTTP errors, redirects, malformed payloads, timeouts, and missing key reject without demo downgrade."""
    with _es256_test_harness() as (server, client, db_calls, actors):
        iss = f"{server.base_url}/auth/v1"
        now_ts = int(time.time())
        es256_tok = server.sign_es256_jwt(
            {
                "sub": str(actors["patient_sub"]),
                "aud": "authenticated",
                "iss": iss,
                "exp": now_ts + 300,
                "email": "aditi.synth@navacare.example",
            }
        )

        # HTTP status failures, redirects (not followed), and invalid JSON
        for status_code, raw_bytes, extra_hdrs in (
            (401, None, None),
            (403, None, None),
            (500, None, None),
            (302, None, {"Location": "https://evil.example/steal"}),
            (200, b"{not-json", None),
            (200, b"[]", None),
        ):
            server.set_user_response(
                status=status_code,
                raw_bytes=raw_bytes,
                extra_headers=extra_hdrs,
            )
            assert (
                client.get(
                    "/api/v1/auth/me",
                    headers={"Authorization": f"Bearer {es256_tok}"},
                ).status_code
                == 401
            )

        # Bounded timeout enforcement (> 0.5s)
        server.set_user_response(
            status=200,
            body={
                "id": str(actors["patient_sub"]),
                "email": "aditi.synth@navacare.example",
                "email_confirmed_at": "2026-12-10T10:00:00Z",
            },
            delay_seconds=1.1,
        )
        assert (
            client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {es256_tok}"},
            ).status_code
            == 401
        )
        assert db_calls == []

        # Production never downgrades to synthetic demo auth
        dev_tok = create_synthetic_demo_token(
            Settings(_env_file=None, app_env="development"),
            hospital_id=actors["hospital_id"],
            actor_type="PATIENT",
            actor_id=actors["patient_actor_id"],
        )
        assert (
            client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {dev_tok}"},
            ).status_code
            == 401
        )

    # Missing SUPABASE_ANON_KEY must fail closed (401) when authoritative /auth/v1/user lookup is needed
    server_no_key = _MockSupabaseAuthServer()
    try:
        sub_id = uuid.uuid4()
        settings_no_key = Settings(
            _env_file=None,
            app_env="production",
            database_url="postgresql+psycopg://careloop_app:pw@127.0.0.1:5432/careloop",
            supabase_url=server_no_key.base_url,
            supabase_anon_key=None,
            supabase_jwt_secret=None,
            cors_allowed_origins="https://careloop-ai.vercel.app",
            rate_limit_enabled=False,
        )
        app_no_key = create_app(settings_no_key)
        app_no_key.dependency_overrides[get_settings] = lambda: settings_no_key
        no_key_db_calls: list[dict[str, Any]] = []
        app_no_key.dependency_overrides[get_db_session_factory] = lambda: (
            lambda: _RecordingFakeSession(
                no_key_db_calls,
                {str(sub_id): (uuid.uuid4(), "PATIENT", uuid.uuid4(), "PATIENT")},
            )
        )
        tok = server_no_key.sign_es256_jwt(
            {
                "sub": str(sub_id),
                "aud": "authenticated",
                "iss": f"{server_no_key.base_url}/auth/v1",
                "exp": int(time.time()) + 300,
                "email": "aditi.synth@navacare.example",
            }
        )
        with TestClient(app_no_key) as client_no_key:
            assert (
                client_no_key.get(
                    "/api/v1/auth/me",
                    headers={"Authorization": f"Bearer {tok}"},
                ).status_code
                == 401
            )
        assert server_no_key.recorded_user_headers == []
        assert no_key_db_calls == []
    finally:
        clear_active_tenant_context()
        server_no_key.close()
