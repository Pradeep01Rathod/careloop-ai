"""Loop-safe shared HTTP connection pool for external provider calls."""

from __future__ import annotations

import asyncio
import threading
import weakref

import httpx

_POOL_BY_LOOP: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncClient] = (
    weakref.WeakKeyDictionary()
)
_SYNC_CLIENT_LOCK = threading.Lock()
_SYNC_CLIENT: httpx.Client | None = None


def get_shared_async_http_client(timeout_seconds: float = 20.0) -> httpx.AsyncClient | None:
    """Return a loop-local keep-alive AsyncClient when inside an active event loop."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None

    client = _POOL_BY_LOOP.get(loop)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(
            timeout=timeout_seconds,
            limits=httpx.Limits(
                max_keepalive_connections=16,
                max_connections=40,
                keepalive_expiry=30.0,
            ),
        )
        _POOL_BY_LOOP[loop] = client
    return client


async def close_loop_shared_http_client() -> None:
    """Close the shared AsyncClient bound to the current asyncio loop cleanly."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    client = _POOL_BY_LOOP.pop(loop, None)
    if client is not None and not client.is_closed:
        await client.aclose()


def get_shared_sync_http_client(timeout_seconds: float = 5.0) -> httpx.Client:
    """Return a thread-safe shared keep-alive httpx.Client for synchronous verification calls."""
    global _SYNC_CLIENT
    with _SYNC_CLIENT_LOCK:
        if _SYNC_CLIENT is None or _SYNC_CLIENT.is_closed:
            _SYNC_CLIENT = httpx.Client(
                timeout=httpx.Timeout(timeout_seconds, connect=min(3.0, timeout_seconds)),
                limits=httpx.Limits(
                    max_keepalive_connections=16,
                    max_connections=40,
                    keepalive_expiry=30.0,
                ),
                follow_redirects=False,
            )
        return _SYNC_CLIENT


def close_shared_sync_http_client() -> None:
    """Close the shared synchronous httpx.Client cleanly during shutdown."""
    global _SYNC_CLIENT
    with _SYNC_CLIENT_LOCK:
        client = _SYNC_CLIENT
        _SYNC_CLIENT = None
    if client is not None and not client.is_closed:
        client.close()
