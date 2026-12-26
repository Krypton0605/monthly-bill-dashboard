"""Tests for automatic & manual iCloud Drive JSON sync (using only tmp_path + fixtures)."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"


def _upload_fixture(client: TestClient, filename: str) -> None:
    content = (FIXTURES / filename).read_bytes()
    resp = client.post(
        "/api/import",
        files={"file": (filename, content, "application/octet-stream")},
    )
    assert resp.status_code == 200, resp.text


def test_auto_sync_runs_after_all_write_operations(tmp_path):
    db_path = tmp_path / "ledger.sqlite"
    sync_path = tmp_path / "icloud" / "月末账单工作台" / "bill-workbench-sync.json"
    app = create_app(db_path=db_path, icloud_sync_path=sync_path)

    with TestClient(app) as client:
        status0 = client.get("/api/sync/icloud/status").json()
        assert status0["exists"] is False
        assert status0["auto_sync_enabled"] is True
        assert status0["last_ok"] is None

        # 1. Import triggers auto-sync without manual POST /api/sync/icloud
        _upload_fixture(client, "wechat_2026-12_demo.xlsx")
        _upload_fixture(client, "alipay_2026-12_demo.csv")
        assert sync_path.is_file()

        status1 = client.get("/api/sync/icloud/status").json()
        assert status1["exists"] is True
        assert status1["last_mode"] == "auto"
        assert status1["last_ok"] is True
        assert status1["last_error"] is None

        snap = json.loads(sync_path.read_text(encoding="utf-8"))
        assert snap["schema_version"] == 1
        assert snap["app_identifier"] == "local.krypton.billworkbench"
        assert snap["transaction_count"] == len(snap["transactions"]) > 0
        seen_ids = set()
        for tx in snap["transactions"]:
            assert isinstance(tx["id"], str) and len(tx["id"]) >= 8
            assert tx["id"] not in seen_ids
            seen_ids.add(tx["id"])
            assert tx["updated_at"].endswith("Z")
            assert tx["created_at"].endswith("Z")
            assert tx["deleted"] is False

        # 2. Confirm refund -> auto-sync updates net_cents
        refund_review = client.get("/api/review?month=2026-12&queue=refund").json()
        assert refund_review["items"]
        first_case = refund_review["items"][0]
        if first_case.get("link_id"):
            r = client.post(
                "/api/review/refund",
                json={"action": "confirm_full", "link_id": first_case["link_id"]},
            )
            assert r.status_code == 200
            snap_after_refund = json.loads(sync_path.read_text(encoding="utf-8"))
            summary = client.get("/api/summary?month=2026-12").json()
            month_net = sum(
                tx["net_cents"]
                for tx in snap_after_refund["transactions"]
                if tx["month"] == "2026-12" and tx["counts_as_spending"]
            )
            assert month_net == summary["spending_cents"]

        # 3. Confirm category -> auto-sync reflects confirmed category
        cat_review = client.get("/api/review?month=2026-12&queue=category").json()
        assert cat_review["items"]
        target_tx_id = cat_review["items"][0]["id"]
        r = client.post(
            "/api/review/category",
            json={
                "tx_id": target_tx_id,
                "category": "食",
                "subcategory": "午餐",
                "remember": False,
            },
        )
        assert r.status_code == 200
        snap_after_cat = json.loads(sync_path.read_text(encoding="utf-8"))
        matched = [tx for tx in snap_after_cat["transactions"] if tx["local_id"] == target_tx_id]
        assert len(matched) == 1
        assert matched[0]["confirmed_category"] == "食"
        assert matched[0]["confirmed_subcategory"] == "午餐"
        assert matched[0]["effective_category"] == "食"

        # 4. Update user note -> auto-sync reflects user_note
        r = client.post(
            "/api/transactions/note",
            json={"tx_id": target_tx_id, "user_note": "自动同步测试备注"},
        )
        assert r.status_code == 200
        snap_after_note = json.loads(sync_path.read_text(encoding="utf-8"))
        matched_note = [tx for tx in snap_after_note["transactions"] if tx["local_id"] == target_tx_id]
        assert matched_note[0]["user_note"] == "自动同步测试备注"

        # 5. Confirm income bucket -> auto-sync reflects confirmed_income_bucket
        side_review = client.get("/api/review?month=2026-12&queue=side").json()
        if side_review["items"]:
            inc_id = side_review["items"][0]["id"]
            r = client.post(
                "/api/review/income",
                json={"tx_id": inc_id, "bucket": "外快", "whitelist": False},
            )
            assert r.status_code == 200
            snap_after_inc = json.loads(sync_path.read_text(encoding="utf-8"))
            matched_inc = [tx for tx in snap_after_inc["transactions"] if tx["local_id"] == inc_id]
            assert matched_inc[0]["confirmed_income_bucket"] == "外快"
            assert matched_inc[0]["effective_income_bucket"] == "外快"

        # 6. Manual fallback still works and records last_mode == "manual"
        manual = client.post("/api/sync/icloud")
        assert manual.status_code == 200
        status_manual = client.get("/api/sync/icloud/status").json()
        assert status_manual["last_mode"] == "manual"
        assert status_manual["last_ok"] is True


def test_auto_sync_failure_does_not_block_normal_writes(tmp_path):
    db_path = tmp_path / "ledger.sqlite"
    # Point target path to an existing directory so os.replace() fails with IsADirectoryError
    bad_sync_target = tmp_path / "blocked_dir"
    bad_sync_target.mkdir()

    app = create_app(db_path=db_path, icloud_sync_path=bad_sync_target)
    with TestClient(app) as client:
        # Import must still succeed even though auto-sync cannot write to bad_sync_target
        _upload_fixture(client, "wechat_2026-12_demo.xlsx")

        status = client.get("/api/sync/icloud/status").json()
        assert status["last_mode"] == "auto"
        assert status["last_ok"] is False
        assert status["last_error"] and "写入 iCloud 同步文件失败" in status["last_error"]

        # Subsequent note update must also succeed and persist in SQLite
        summary = client.get("/api/summary?month=2026-12").json()
        assert summary["transaction_count"] > 0

        cat_review = client.get("/api/review?month=2026-12&queue=category").json()
        tx_id = cat_review["items"][0]["id"]
        note_resp = client.post(
            "/api/transactions/note",
            json={"tx_id": tx_id, "user_note": "失败不阻塞"},
        )
        assert note_resp.status_code == 200
        assert note_resp.json()["user_note"] == "失败不阻塞"


def test_sync_json_download_matches_summary(tmp_path):
    db_path = tmp_path / "ledger.sqlite"
    sync_path = tmp_path / "icloud" / "bill-workbench-sync.json"
    app = create_app(db_path=db_path, icloud_sync_path=sync_path)

    with TestClient(app) as client:
        _upload_fixture(client, "wechat_2026-12_demo.xlsx")
        dl = client.get("/api/export/sync-json")
        assert dl.status_code == 200
        assert "bill-workbench-sync.json" in dl.headers.get("content-disposition", "")
        snapshot = dl.json()
        summary = client.get("/api/summary?month=2026-12").json()
        assert snapshot["transaction_count"] == summary["transaction_count"]


def test_bidirectional_merge_lww_and_no_clobber(tmp_path):
    """Mac pulls newer iPhone edits on refresh & before auto-sync without overwriting them."""
    db_path = tmp_path / "ledger.sqlite"
    sync_path = tmp_path / "icloud" / "bill-workbench-sync.json"
    app = create_app(db_path=db_path, icloud_sync_path=sync_path)

    with TestClient(app) as client:
        _upload_fixture(client, "wechat_2026-12_demo.xlsx")
        _upload_fixture(client, "alipay_2026-12_demo.csv")
        assert sync_path.is_file()

        snap = json.loads(sync_path.read_text(encoding="utf-8"))
        out_txs = [tx for tx in snap["transactions"] if tx["direction"] == "out"]
        assert len(out_txs) >= 2
        tx_a = out_txs[0]
        tx_b = out_txs[1]

        # Simulate iPhone editing tx_a with a future updated_at timestamp
        future_ts = "2099-01-01T12:00:00Z"
        tx_a["confirmed_category"] = "住"
        tx_a["confirmed_subcategory"] = "日用"
        tx_a["user_note"] = "手机端修改的备注"
        tx_a["updated_at"] = future_ts
        sync_path.write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")

        # Now Mac edits DIFFERENT record tx_b BEFORE refreshing -> Mac's auto-sync
        # MUST merge tx_a from iCloud FIRST and NOT clobber tx_a when writing back!
        r = client.post(
            "/api/transactions/note",
            json={"tx_id": tx_b["local_id"], "user_note": "Mac端修改的备注"},
        )
        assert r.status_code == 200

        # Check both SQLite (via API) and the newly written iCloud JSON contain BOTH edits!
        after_snap = json.loads(sync_path.read_text(encoding="utf-8"))
        by_id = {tx["id"]: tx for tx in after_snap["transactions"]}
        assert by_id[tx_a["id"]]["confirmed_category"] == "住"
        assert by_id[tx_a["id"]]["confirmed_subcategory"] == "日用"
        assert by_id[tx_a["id"]]["user_note"] == "手机端修改的备注"
        assert by_id[tx_a["id"]]["updated_at"] == future_ts
        assert by_id[tx_b["id"]]["user_note"] == "Mac端修改的备注"

        # Conflict LWW check: simulate stale iPhone write with OLDER updated_at -> Mac wins
        stale_snap = json.loads(sync_path.read_text(encoding="utf-8"))
        for tx in stale_snap["transactions"]:
            if tx["id"] == tx_b["id"]:
                tx["user_note"] = "过期的手机备注"
                tx["updated_at"] = "2000-01-01T00:00:00Z"
        sync_path.write_text(json.dumps(stale_snap, ensure_ascii=False, indent=2), encoding="utf-8")

        # Refresh on Mac -> stale iPhone edit must be ignored
        client.get("/api/summary?month=2026-12")
        txs_resp = client.get("/api/transactions?start=2026-12-01&end=2026-12-31").json()
        matched_b = [tx for tx in txs_resp["transactions"] if tx["id"] == tx_b["local_id"]]
        assert matched_b[0]["user_note"] == "Mac端修改的备注"


def test_bidirectional_merge_soft_delete_hides_on_mac(tmp_path):
    """Soft-delete (`deleted: true`) from iPhone propagates to Mac SQLite and hides the row."""
    db_path = tmp_path / "ledger.sqlite"
    sync_path = tmp_path / "icloud" / "bill-workbench-sync.json"
    app = create_app(db_path=db_path, icloud_sync_path=sync_path)

    with TestClient(app) as client:
        _upload_fixture(client, "wechat_2026-12_demo.xlsx")
        before_summary = client.get("/api/summary?month=2026-12").json()

        snap = json.loads(sync_path.read_text(encoding="utf-8"))
        target = next(tx for tx in snap["transactions"] if tx["direction"] == "out" and tx["counts_as_spending"])
        target["deleted"] = True
        target["updated_at"] = "2099-01-02T00:00:00Z"
        sync_path.write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")

        # Opening/refreshing Mac pulls the soft delete
        after_summary = client.get("/api/summary?month=2026-12").json()
        assert after_summary["transaction_count"] == before_summary["transaction_count"] - 1
        assert after_summary["spending_cents"] == before_summary["spending_cents"] - target["net_cents"]

        # Manual sync preserves tombstone in JSON
        client.post("/api/sync/icloud")
        re_snap = json.loads(sync_path.read_text(encoding="utf-8"))
        by_id = {tx["id"]: tx for tx in re_snap["transactions"]}
        assert by_id[target["id"]]["deleted"] is True
        assert re_snap["transaction_count"] == after_summary["transaction_count"]
