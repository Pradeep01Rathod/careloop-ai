"""Non-destructive demo maintenance utility for inserting upcoming synthetic slots.

Usage (PowerShell from C:\\careloop\\backend):
    .\\.venv\\Scripts\\python.exe -m app.db.refresh_demo_slots --days-ahead 3

This utility strictly inserts missing future AVAILABLE slots for the synthetic
demonstration hospital using ON CONFLICT DO NOTHING and never updates, cancels,
truncates, or deletes existing appointment slots or appointments.
"""

from __future__ import annotations

import argparse

from app.db.seed import extend_synthetic_future_slots
from app.db.session import get_session_factory


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Non-destructively insert upcoming synthetic demo appointment slots."
    )
    parser.add_argument(
        "--days-ahead",
        type=int,
        default=3,
        help="Number of upcoming days in Asia/Kolkata to populate (1-14).",
    )
    args = parser.parse_args()

    factory = get_session_factory()
    with factory() as session:
        inserted = extend_synthetic_future_slots(session, days_ahead=args.days_ahead)
    print(f"Non-destructive demo slot maintenance complete. Newly inserted slots: {inserted}")


if __name__ == "__main__":
    main()
