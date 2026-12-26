"""Build the standalone Python backend sidecar (onedir) for Tauri."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / "scripts" / "sidecar_entry.py"
SIDECAR_DIR = ROOT / "src-tauri" / "resources" / "sidecar"
LEGACY_BINARIES_DIR = ROOT / "src-tauri" / "binaries"
BUILD_ROOT = ROOT / "build" / "sidecar"
BINARY_NAME = "workbench-backend"


def build_sidecar() -> Path:
    if sys.platform != "darwin":
        raise RuntimeError(f"Unsupported platform for Mac sidecar build: {sys.platform}")

    workpath = BUILD_ROOT / "work"
    distpath = BUILD_ROOT / "dist"
    specpath = BUILD_ROOT / "spec"
    cachepath = BUILD_ROOT / "pyinstaller-cache"
    for folder in (workpath, distpath, specpath, cachepath):
        folder.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "PYINSTALLER_CONFIG_DIR": str(cachepath)}

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--name",
        BINARY_NAME,
        "--workpath",
        str(workpath),
        "--distpath",
        str(distpath),
        "--specpath",
        str(specpath),
        "--paths",
        str(ROOT),
        "--add-data",
        f"{ROOT / 'app' / 'schema.sql'}:app",
        "--add-data",
        f"{ROOT / 'app' / 'static'}:app/static",
        "--hidden-import",
        "openpyxl",
        "--hidden-import",
        "uvicorn.logging",
        "--hidden-import",
        "uvicorn.loops",
        "--hidden-import",
        "uvicorn.loops.auto",
        "--hidden-import",
        "uvicorn.protocols",
        "--hidden-import",
        "uvicorn.protocols.http",
        "--hidden-import",
        "uvicorn.protocols.http.auto",
        "--hidden-import",
        "uvicorn.protocols.websockets",
        "--hidden-import",
        "uvicorn.protocols.websockets.auto",
        "--hidden-import",
        "uvicorn.lifespan",
        "--hidden-import",
        "uvicorn.lifespan.on",
        "--hidden-import",
        "multipart",
        "--hidden-import",
        "python_multipart",
        str(ENTRY),
    ]
    subprocess.run(cmd, check=True, cwd=str(ROOT), env=env)

    built_dir = distpath / BINARY_NAME
    built_exe = built_dir / BINARY_NAME
    if not built_exe.is_file():
        raise RuntimeError(f"Expected sidecar binary not found: {built_exe}")

    if SIDECAR_DIR.exists():
        shutil.rmtree(SIDECAR_DIR)
    SIDECAR_DIR.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(built_dir, SIDECAR_DIR, symlinks=True)
    dest_exe = SIDECAR_DIR / BINARY_NAME
    dest_exe.chmod(0o755)

    # Clean up old onefile binary so it is not left around.
    if LEGACY_BINARIES_DIR.exists():
        shutil.rmtree(LEGACY_BINARIES_DIR)

    return dest_exe


if __name__ == "__main__":
    out = build_sidecar()
    print(f"Built onedir sidecar: {out}")
