"""Standalone PostgreSQL-backed Recovery Worker for CareLoop AI.

Usage (PowerShell from C:\\careloop\\backend):
    .\\.venv\\Scripts\\python.exe -m app.workers.recovery_worker --once
    .\\.venv\\Scripts\\python.exe -m app.workers.recovery_worker --poll-interval 2.0
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import socket
import threading
import uuid

from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.db.session import dispose_engine, get_session_factory
from app.services.recovery_service import RecoveryService

logger = logging.getLogger("careloop.recovery_worker")


def _default_worker_id() -> str:
    return f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"


class RecoveryWorker:
    """Polling recovery worker using PostgreSQL SKIP LOCKED and lease fencing."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        worker_id: str | None = None,
        settings: Settings | None = None,
        service: RecoveryService | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._worker_id = worker_id or _default_worker_id()
        self._settings = settings or get_settings()
        self._service = service or RecoveryService()
        self._stop_event = threading.Event()

    @property
    def worker_id(self) -> str:
        return self._worker_id

    def stop(self) -> None:
        """Signal the worker loop to exit cleanly after the current cycle."""
        self._stop_event.set()

    def run_once(
        self,
        *,
        hospital_id: uuid.UUID | None = None,
        abandoned_threshold_seconds: int | None = None,
        batch_size: int | None = None,
        lease_seconds: int | None = None,
    ) -> dict[str, object]:
        result = self._service.run_worker_cycle(
            self._session_factory,
            worker_id=self._worker_id,
            hospital_id=hospital_id,
            abandoned_threshold_seconds=abandoned_threshold_seconds,
            batch_size=batch_size,
            lease_seconds=lease_seconds,
            settings=self._settings,
        )
        logger.info(
            json.dumps(
                {
                    "event": "recovery_worker_cycle",
                    "worker_id": self._worker_id,
                    **result,
                },
                default=str,
            )
        )
        return result

    def run_forever(
        self,
        *,
        poll_interval_seconds: float | None = None,
        max_cycles: int | None = None,
    ) -> int:
        interval = (
            poll_interval_seconds
            if poll_interval_seconds is not None
            else self._settings.recovery_poll_interval_seconds
        )
        cycles = 0
        logger.info(
            json.dumps(
                {
                    "event": "recovery_worker_started",
                    "worker_id": self._worker_id,
                    "poll_interval_seconds": interval,
                }
            )
        )
        while not self._stop_event.is_set():
            try:
                self.run_once()
            except Exception as exc:
                logger.warning(
                    json.dumps(
                        {
                            "event": "recovery_worker_cycle_error",
                            "worker_id": self._worker_id,
                            "error_type": type(exc).__name__,
                        }
                    )
                )
            cycles += 1
            if max_cycles is not None and cycles >= max_cycles:
                break
            self._stop_event.wait(timeout=interval)
        logger.info(
            json.dumps(
                {
                    "event": "recovery_worker_stopped",
                    "worker_id": self._worker_id,
                    "cycles_completed": cycles,
                }
            )
        )
        return cycles


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    parser = argparse.ArgumentParser(description="CareLoop AI PostgreSQL Recovery Worker")
    parser.add_argument("--once", action="store_true", help="Run a single cycle and exit.")
    parser.add_argument("--poll-interval", type=float, default=None)
    parser.add_argument("--worker-id", type=str, default=None)
    parser.add_argument("--lease-seconds", type=int, default=None)
    parser.add_argument("--max-cycles", type=int, default=None)
    args = parser.parse_args()

    worker = RecoveryWorker(
        get_session_factory(),
        worker_id=args.worker_id,
    )

    def _handle_signal(_signum: int, _frame: object) -> None:
        worker.stop()

    signal.signal(signal.SIGINT, _handle_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_signal)

    try:
        if args.once:
            summary = worker.run_once(lease_seconds=args.lease_seconds)
            print(json.dumps(summary, indent=2, default=str))
        else:
            worker.run_forever(
                poll_interval_seconds=args.poll_interval,
                max_cycles=args.max_cycles,
            )
    finally:
        dispose_engine()


if __name__ == "__main__":
    main()
