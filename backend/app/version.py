"""The release this code belongs to, and the commit it was built from.

__version__ is the one place the backend's version is written (pyproject.toml reads it); the CLI
(cli/acct/__init__.py) and the frontend (package.json) carry the same number, and
scripts/release.sh changes all three. A release is the git tag v<__version__>.
"""
from __future__ import annotations

import os
import subprocess
from functools import lru_cache
from pathlib import Path

__version__ = "0.3.0"

_REPO = Path(__file__).resolve().parents[2]  # backend/app/version.py -> the checkout


@lru_cache(maxsize=1)
def commit() -> str | None:
    """The git commit being run, or None when it can't be told.

    In order: BACKOFFICE_COMMIT (set by a Docker build or a deploy tool), a REVISION file at the
    top of the checkout (written by deploy tools that copy the code without .git), git itself.
    """
    value = os.environ.get("BACKOFFICE_COMMIT", "").strip()
    if value:
        return value
    revision = _REPO / "REVISION"
    if revision.is_file():
        value = revision.read_text().strip()
        if value:
            return value
    if (_REPO / ".git").exists():
        try:
            out = subprocess.run(
                ["git", "-C", str(_REPO), "rev-parse", "HEAD"],
                capture_output=True, text=True, timeout=5, check=True,
            )
            return out.stdout.strip() or None
        except (OSError, subprocess.SubprocessError):
            return None
    return None


def parse(version: str) -> tuple[int, int, int] | None:
    """'0.2.0' or 'v0.2.0' -> (0, 2, 0); None if it isn't a plain release version."""
    parts = version.strip().removeprefix("v").split(".")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        return None
    return int(parts[0]), int(parts[1]), int(parts[2])
