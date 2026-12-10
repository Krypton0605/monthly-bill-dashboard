"""Build the macOS Dock launcher bundle (月末账单工作台.app)."""

from __future__ import annotations

import plistlib
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_NAME = "月末账单工作台"
BUNDLE_DIR = ROOT / f"{APP_NAME}.app"
SWIFT_SOURCE = ROOT / "scripts" / "macos_launcher.swift"

ICON_SWIFT = r"""
import Cocoa

let outPath = CommandLine.arguments[1]
let size = 1024
guard let rep = NSBitmapImageRep(
    bitmapDataPlanes: nil,
    pixelsWide: size,
    pixelsHigh: size,
    bitsPerSample: 8,
    samplesPerPixel: 4,
    hasAlpha: true,
    isPlanar: false,
    colorSpaceName: .deviceRGB,
    bytesPerRow: 0,
    bitsPerPixel: 0
) else {
    fatalError("Could not allocate bitmap")
}

NSGraphicsContext.saveGraphicsState()
guard let ctx = NSGraphicsContext(bitmapImageRep: rep) else {
    fatalError("Could not create graphics context")
}
NSGraphicsContext.current = ctx

let full = NSRect(x: 0, y: 0, width: size, height: size)
NSColor.clear.setFill()
full.fill()

let cardRect = NSRect(x: 72, y: 72, width: 880, height: 880)
let cardPath = NSBezierPath(roundedRect: cardRect, xRadius: 200, yRadius: 200)
let paperTop = NSColor(calibratedRed: 0.965, green: 0.933, blue: 0.875, alpha: 1.0)
let paperBottom = NSColor(calibratedRed: 0.902, green: 0.851, blue: 0.761, alpha: 1.0)
let gradient = NSGradient(starting: paperBottom, ending: paperTop)!
gradient.draw(in: cardPath, angle: 90)

NSColor(calibratedRed: 0.867, green: 0.812, blue: 0.722, alpha: 1.0).setStroke()
cardPath.lineWidth = 14
cardPath.stroke()

ctx.cgContext.saveGState()
ctx.cgContext.translateBy(x: 512, y: 512)
ctx.cgContext.rotate(by: -8.0 * .pi / 180.0)

let sealRect = NSRect(x: -250, y: -250, width: 500, height: 500)
let sealPath = NSBezierPath(roundedRect: sealRect, xRadius: 48, yRadius: 48)
NSColor(calibratedRed: 0.612, green: 0.184, blue: 0.184, alpha: 1.0).setFill()
sealPath.fill()

let innerRect = sealRect.insetBy(dx: 24, dy: 24)
let innerPath = NSBezierPath(roundedRect: innerRect, xRadius: 32, yRadius: 32)
NSColor(calibratedRed: 0.973, green: 0.937, blue: 0.894, alpha: 0.35).setStroke()
innerPath.lineWidth = 10
innerPath.stroke()

let font = NSFont(name: "Songti SC", size: 320)
    ?? NSFont(name: "STSong", size: 320)
    ?? NSFont.systemFont(ofSize: 300, weight: .bold)
let attrs: [NSAttributedString.Key: Any] = [
    .font: font,
    .foregroundColor: NSColor(calibratedRed: 0.973, green: 0.937, blue: 0.894, alpha: 1.0),
]
let glyph = "账" as NSString
let glyphSize = glyph.size(withAttributes: attrs)
let glyphOrigin = NSPoint(x: -glyphSize.width / 2.0, y: -glyphSize.height / 2.0 + 10)
glyph.draw(at: glyphOrigin, withAttributes: attrs)

ctx.cgContext.restoreGState()
NSGraphicsContext.restoreGraphicsState()

guard let pngData = rep.representation(using: .png, properties: [:]) else {
    fatalError("Could not encode PNG")
}
try pngData.write(to: URL(fileURLWithPath: outPath))
"""


def _pack_icns(png_by_type: list[tuple[bytes, Path]], dest_icns: Path) -> None:
    chunks = bytearray()
    for ostype, png_path in png_by_type:
        data = png_path.read_bytes()
        chunks.extend(ostype)
        chunks.extend(struct.pack(">I", 8 + len(data)))
        chunks.extend(data)
    header = b"icns" + struct.pack(">I", 8 + len(chunks))
    dest_icns.write_bytes(header + chunks)


def _build_icns(dest_icns: Path, module_cache: Path) -> None:
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        tmp_dir = Path(tmp)
        icon_swift = tmp_dir / "make_icon.swift"
        icon_swift.write_text(ICON_SWIFT, encoding="utf-8")
        master_png = tmp_dir / "master.png"
        subprocess.run(
            ["swift", "-module-cache-path", str(module_cache), str(icon_swift), str(master_png)],
            check=True,
        )

        resized: dict[int, Path] = {1024: master_png}
        for px in (16, 32, 64, 128, 256, 512):
            out_png = tmp_dir / f"icon_{px}.png"
            subprocess.run(
                ["sips", "-z", str(px), str(px), str(master_png), "--out", str(out_png)],
                check=True,
                stdout=subprocess.DEVNULL,
            )
            resized[px] = out_png

        entries = [
            (b"icp4", resized[16]),
            (b"icp5", resized[32]),
            (b"ic11", resized[32]),
            (b"icp6", resized[64]),
            (b"ic12", resized[64]),
            (b"ic07", resized[128]),
            (b"ic13", resized[256]),
            (b"ic08", resized[256]),
            (b"ic14", resized[512]),
            (b"ic09", resized[512]),
            (b"ic10", resized[1024]),
        ]
        _pack_icns(entries, dest_icns)


def build_bundle(output: Path = BUNDLE_DIR) -> Path:
    if output.exists():
        shutil.rmtree(output)
    macos_dir = output / "Contents" / "MacOS"
    resources_dir = output / "Contents" / "Resources"
    macos_dir.mkdir(parents=True)
    resources_dir.mkdir(parents=True)

    executable = macos_dir / "WorkbenchLauncher"
    with tempfile.TemporaryDirectory(dir="/tmp") as cache_tmp:
        module_cache = Path(cache_tmp) / "swift-module-cache"
        module_cache.mkdir()
        subprocess.run(
            [
                "swiftc",
                "-O",
                "-module-cache-path",
                str(module_cache),
                "-framework",
                "Cocoa",
                str(SWIFT_SOURCE),
                "-o",
                str(executable),
            ],
            check=True,
        )
        executable.chmod(0o755)
        _build_icns(resources_dir / "AppIcon.icns", module_cache)

    info = {
        "CFBundleDevelopmentRegion": "zh_CN",
        "CFBundleDisplayName": APP_NAME,
        "CFBundleExecutable": "WorkbenchLauncher",
        "CFBundleIconFile": "AppIcon",
        "CFBundleIdentifier": "local.krypton.billworkbench",
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleName": APP_NAME,
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": "1.0",
        "CFBundleVersion": "1",
        "LSMinimumSystemVersion": "13.0",
        "NSHighResolutionCapable": True,
        "NSAppTransportSecurity": {
            "NSAllowsLocalNetworking": True,
        },
    }
    with (output / "Contents" / "Info.plist").open("wb") as fh:
        plistlib.dump(info, fh)
    (output / "Contents" / "PkgInfo").write_text("APPL????", encoding="ascii")
    return output


def launcher_project_root(bundle_path: Path) -> Path:
    """Repo root the Dock launcher should use: the directory that contains the .app."""
    return Path(bundle_path).resolve().parent


if __name__ == "__main__":
    built = build_bundle()
    print(f"Built {built}")
