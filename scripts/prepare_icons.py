"""Decode the app icons stored as base64 text into binary icon files.

The icons live in the repo as ``src-tauri/icons/icon.icns.b64`` and
``icon.png.b64`` (plain text), because the sync route used for this repo
only carries UTF-8 files. Running this script materialises
``icon.icns`` / ``icon.png`` next to them, which is what
``src-tauri/tauri.conf.json`` references when bundling. It runs
automatically as part of ``npm run build:mac``.
"""

from __future__ import annotations

import base64
from pathlib import Path

ICONS_DIR = Path(__file__).resolve().parents[1] / "src-tauri" / "icons"


def main() -> None:
    for name in ("icon.icns", "icon.png"):
        encoded = (ICONS_DIR / f"{name}.b64").read_text(encoding="ascii")
        (ICONS_DIR / name).write_bytes(base64.b64decode(encoded))
        print(f"wrote {ICONS_DIR / name}")


if __name__ == "__main__":
    main()
