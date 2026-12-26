"""Decode the app icons stored as base64 text into binary icon files.

The icons live in the repo as ``src-tauri/icons/icon.icns.b64`` and
``icon.png.b64`` (plain text), because the sync route used for this repo
only carries UTF-8 files. Running this script materialises
``icon.icns`` / ``icon.png`` next to them, which is what
``src-tauri/tauri.conf.json`` references when bundling. It runs
automatically as part of ``npm run build:mac``. It also decodes the
iPhone ``AppIcon.png`` from its ``.b64`` sibling; run it once after a
fresh clone before building the iOS app in Xcode.
"""

from __future__ import annotations

import base64
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ICONS_DIR = ROOT / "src-tauri" / "icons"
IOS_ICON = (
    ROOT
    / "ios/BillWorkbenchMobile/BillWorkbenchMobile/Assets.xcassets"
    / "AppIcon.appiconset/AppIcon.png"
)


def _decode(encoded_path: Path, out_path: Path) -> None:
    encoded = encoded_path.read_text(encoding="ascii")
    out_path.write_bytes(base64.b64decode(encoded))
    print(f"wrote {out_path}")


def main() -> None:
    for name in ("icon.icns", "icon.png"):
        _decode(ICONS_DIR / f"{name}.b64", ICONS_DIR / name)
    _decode(Path(f"{IOS_ICON}.b64"), IOS_ICON)


if __name__ == "__main__":
    main()
