"""Top-level wrapper to execute the idempotent Phase 2 synthetic hospital seed."""

from pathlib import Path
import sys

_REPO_ROOT = Path(__file__).resolve().parents[2]
_BACKEND_DIR = _REPO_ROOT / "backend"
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.db.seed import main  # noqa: E402

if __name__ == "__main__":
    main()
