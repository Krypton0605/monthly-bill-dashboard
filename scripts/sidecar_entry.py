"""PyInstaller entrypoint for the bundled Tauri Python backend sidecar."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def _ensure_default_db() -> None:
    if os.environ.get("WORKBENCH_DB"):
        return
    if getattr(sys, "frozen", False):
        data_dir = Path.home() / "Library" / "Application Support" / "local.krypton.billworkbench"
        data_dir.mkdir(parents=True, exist_ok=True)
        os.environ["WORKBENCH_DB"] = str(data_dir / "workbench.sqlite")


def main() -> None:
    _ensure_default_db()
    from app.__main__ import main as run_server

    run_server()


if __name__ == "__main__":
    main()
