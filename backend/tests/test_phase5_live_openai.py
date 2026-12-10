"""Live OpenAI (gpt-5-nano) integration smoke tests — clearly separated from mocked tests.

Skipped automatically when OPENAI_API_KEY is unconfigured or OpenAI is unreachable.
Resets cached readiness state on teardown so existing readiness tests remain deterministic.
"""

from __future__ import annotations

import asyncio

from fastapi.testclient import TestClient
import pytest

from app.ai.openai_client import (
    OpenAIIntentClient,
    set_cached_openai_verification,
)
from app.core.config import get_settings
from app.main import create_app


@pytest.mark.live_ai
def test_live_openai_gpt5_nano_structured_intent_and_readiness() -> None:
    settings = get_settings()
    if not settings.is_openai_configured:
        pytest.skip("OPENAI_API_KEY is not configured.")

    client = OpenAIIntentClient(settings)
    try:
        probe = asyncio.run(client.verify_integration())
        if not probe.verified and probe.note and "Connection" in probe.note:
            pytest.skip("OpenAI API unreachable from current sandbox/network environment.")
        assert probe.verified is True
        assert probe.model is not None and "gpt-5-nano" in probe.model

        # Verify /ready reflects cached verified OpenAI status without breaking overall separation
        test_client = TestClient(create_app())
        ready_resp = test_client.get("/ready")
        assert ready_resp.status_code == 503
        body = ready_resp.json()
        assert body["openai_verification"]["verified"] is True
        assert body["checks"]["openai"] == "connected"
        assert body["ready"] is False

        # Verify real structured intent parsing with telemetry
        res = asyncio.run(
            client.extract_intent(
                user_message="Hi, I would like to book a Cardiology appointment for tomorrow morning.",
                current_state="INTENT_DISCOVERY",
                active_intent=None,
                has_pending_confirmation=False,
                safe_context_summary="",
            )
        )
        if res.provider_status == "unavailable":
            pytest.skip("OpenAI API unreachable from current sandbox/network environment.")
        assert res.provider_status == "ok"
        assert res.parsed is not None
        assert res.parsed.intent in {"BOOK_APPOINTMENT", "FIND_DEPARTMENT", "CHECK_AVAILABILITY"}
        assert res.total_tokens > 0
        assert res.latency_ms > 0.0
    finally:
        set_cached_openai_verification(None)
