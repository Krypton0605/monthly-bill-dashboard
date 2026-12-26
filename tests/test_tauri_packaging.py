"""Checks for the Tauri macOS desktop app packaging configuration."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_tauri_config_and_sidecar_layout():
    conf_path = ROOT / "src-tauri" / "tauri.conf.json"
    conf = json.loads(conf_path.read_text(encoding="utf-8"))

    assert conf["productName"] == "月末账单工作台"
    assert conf["identifier"] == "local.krypton.billworkbench"
    assert "app" in conf["bundle"]["targets"]
    assert conf["bundle"]["resources"]["resources/sidecar"] == "sidecar"

    build_sidecar = (ROOT / "scripts" / "build_sidecar.py").read_text(encoding="utf-8")
    assert "--onedir" in build_sidecar
    assert "--onefile" not in build_sidecar

    lib_rs = (ROOT / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")
    assert "pick_free_port" in lib_rs
    assert "app_data_dir" in lib_rs
    assert "migrate_legacy_data" in lib_rs
    assert "DownloadEvent::Requested" in lib_rs
    assert "WindowEvent::CloseRequested" in lib_rs
    assert "RunEvent::ExitRequested" in lib_rs
    assert "SIGTERM" in lib_rs
    assert "WORKBENCH_DB" in lib_rs

    entry = (ROOT / "scripts" / "sidecar_entry.py").read_text(encoding="utf-8")
    assert "WORKBENCH_DB" in entry
    assert "Application Support" in entry
