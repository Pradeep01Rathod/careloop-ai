"""Lightweight sliding-window request rate limiter for CareLoop AI APIs."""

from __future__ import annotations

from collections import deque
import threading
import time

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from app.core.config import Settings
from app.schemas.common import ErrorDetail, ErrorResponse


class InMemoryRateLimiter:
    """Thread-safe sliding window limiter keyed by (bucket, client_ip)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._hits: dict[tuple[str, str], deque[float]] = {}

    def check(self, *, bucket: str, client_key: str, limit: int, window_seconds: float = 60.0) -> tuple[bool, int]:
        now = time.monotonic()
        cutoff = now - window_seconds
        key = (bucket, client_key)
        with self._lock:
            dq = self._hits.get(key)
            if dq is None:
                dq = deque()
                self._hits[key] = dq
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= limit:
                retry_after = max(1, int(window_seconds - (now - dq[0])) + 1)
                return False, retry_after
            dq.append(now)
            if len(self._hits) > 4096:
                stale = [k for k, v in self._hits.items() if not v or v[-1] <= cutoff]
                for sk in stale:
                    self._hits.pop(sk, None)
            return True, 0


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Enforce bounded per-IP request rates across API, voice, and auth endpoints."""

    def __init__(self, app, *, settings: Settings) -> None:  # type: ignore[no-untyped-def]
        super().__init__(app)
        self._settings = settings
        self._limiter = InMemoryRateLimiter()

    async def dispatch(self, request: Request, call_next):  # type: ignore[no-untyped-def]
        path = request.url.path
        if not self._settings.rate_limit_enabled or path in ("/health", "/ready", "/docs", "/openapi.json", "/redoc"):
            return await call_next(request)

        forwarded = request.headers.get("x-forwarded-for", "")
        client_ip = (
            forwarded.split(",")[0].strip()
            if forwarded
            else (request.client.host if request.client else "unknown")
        )

        if path.startswith("/api/v1/voice") or path.startswith("/api/v1/auth"):
            bucket = "voice_or_auth"
            limit = self._settings.rate_limit_voice_per_minute
        else:
            bucket = "api_general"
            limit = self._settings.rate_limit_requests_per_minute

        allowed, retry_after = self._limiter.check(bucket=bucket, client_key=client_ip, limit=limit)
        if not allowed:
            body = ErrorResponse(
                error=ErrorDetail(
                    code="RATE_LIMITED",
                    message="Too many requests. Please slow down and retry shortly.",
                    details={"bucket": bucket, "retry_after_seconds": retry_after},
                )
            ).model_dump()
            return JSONResponse(
                status_code=429,
                content=body,
                headers={"Retry-After": str(retry_after)},
            )
        return await call_next(request)
