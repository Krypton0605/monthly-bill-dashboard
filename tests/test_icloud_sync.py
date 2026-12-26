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

        # Simulate iPhone editing tx_a with a future per-field timestamp
        future_ts = "2099-01-01T12:00:00.000Z"
        tx_a["confirmed_category"] = "住"
        tx_a["confirmed_subcategory"] = "日用"
        tx_a["category_updated_at"] = future_ts
        tx_a["user_note"] = "手机端修改的备注"
        tx_a["note_updated_at"] = future_ts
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
        target["deleted_updated_at"] = "2099-01-02T00:00:00.000Z"
        target["updated_at"] = "2099-01-02T00:00:00.000Z"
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


def test_per_field_merge_phone_note_does_not_clobber_mac_category_and_refund(tmp_path):
    """Regression test for Fix 1: phone editing ONLY user_note must NOT clobber Mac's category or refund."""
    import re

    db_path = tmp_path / "ledger.sqlite"
    sync_path = tmp_path / "icloud" / "bill-workbench-sync.json"
    app = create_app(db_path=db_path, icloud_sync_path=sync_path)

    with TestClient(app) as client:
        _upload_fixture(client, "wechat_2026-12_demo.xlsx")
        _upload_fixture(client, "alipay_2026-12_demo.csv")

        # Snapshot before Mac edits (simulating what iPhone had downloaded earlier)
        phone_stale_base = json.loads(sync_path.read_text(encoding="utf-8"))

        # Confirm a refund case on Mac
        refund_cases = client.get("/api/review?month=2026-12&queue=refund").json()["items"]
        pair_case = next(c for c in refund_cases if c.get("kind") == "pair" and c.get("original"))
        refund_orig_id = pair_case["original"]["id"]
        r_ref = client.post(
            "/api/review/refund",
            json={"action": "confirm_full", "link_id": pair_case["id"]},
        )
        assert r_ref.status_code == 200

        # Confirm category on that same transaction on Mac
        r_cat = client.post(
            "/api/review/category",
            json={
                "tx_id": refund_orig_id,
                "category": "食",
                "subcategory": "水果",
                "remember": False,
            },
        )
        assert r_cat.status_code == 200

        # Verify Fix 4: millisecond precision UTC timestamps
        mac_snap = json.loads(sync_path.read_text(encoding="utf-8"))
        mac_tx = next(tx for tx in mac_snap["transactions"] if tx["local_id"] == refund_orig_id)
        ms_pattern = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")
        assert ms_pattern.match(mac_tx["updated_at"])
        assert ms_pattern.match(mac_tx["category_updated_at"])
        assert ms_pattern.match(mac_tx["refund_updated_at"])

        # Now simulate iPhone editing ONLY user_note on its older copy (without Mac's category/refund)
        for tx in phone_stale_base["transactions"]:
            if tx["local_id"] == refund_orig_id:
                tx["confirmed_category"] = None
                tx["confirmed_subcategory"] = None
                tx["category_updated_at"] = ""
                tx["refund_status"] = "none"
                tx["refund_offset_cents"] = 0
                tx["refund_updated_at"] = ""
                tx["user_note"] = "手机只改了这条备注"
                tx["note_updated_at"] = "2099-06-01T10:00:00.500Z"
                tx["updated_at"] = "2099-06-01T10:00:00.500Z"
        sync_path.write_text(json.dumps(phone_stale_base, ensure_ascii=False, indent=2), encoding="utf-8")

        # Mac refreshes & writes back -> MUST keep Mac's category + refund AND pull iPhone's note!
        client.get("/api/summary?month=2026-12")
        client.post("/api/sync/icloud")

        merged_snap = json.loads(sync_path.read_text(encoding="utf-8"))
        merged_tx = next(tx for tx in merged_snap["transactions"] if tx["local_id"] == refund_orig_id)
        assert merged_tx["confirmed_category"] == "食"
        assert merged_tx["confirmed_subcategory"] == "水果"
        assert merged_tx["refund_status"] == "confirmed"
        assert merged_tx["refund_offset_cents"] == merged_tx["amount_cents"]
        assert merged_tx["user_note"] == "手机只改了这条备注"


def test_soft_delete_filters_refund_and_cross_platform_and_restores_on_api_or_reimport(tmp_path):
    """Regression tests for Fix 2 & Fix 3: deleted filtering everywhere + restore API + re-import revival."""
    db_path = tmp_path / "ledger.sqlite"
    sync_path = tmp_path / "icloud" / "bill-workbench-sync.json"
    app = create_app(db_path=db_path, icloud_sync_path=sync_path)

    with TestClient(app) as client:
        _upload_fixture(client, "wechat_2026-12_demo.xlsx")
        _upload_fixture(client, "alipay_2026-12_demo.csv")

        summary_before = client.get("/api/summary?month=2026-12").json()
        assert summary_before["cross_platform_open"] >= 1
        refund_before = client.get("/api/review?month=2026-12&queue=refund").json()["items"]
        assert len(refund_before) >= 1

        # Find a cross-platform flagged tx and a refund original tx, soft-delete both via iCloud
        snap = json.loads(sync_path.read_text(encoding="utf-8"))
        cross_tx = next(tx for tx in snap["transactions"] if tx["cross_platform"])
        refund_tx_local_id = refund_before[0]["original"]["id"]

        import time
        from app.db import utc_now

        # Use a real current timestamp (not year 2099) so subsequent restore/reimport is genuinely newer
        del_ts = utc_now()
        for tx in snap["transactions"]:
            if tx["id"] == cross_tx["id"] or tx["local_id"] == refund_tx_local_id:
                tx["deleted"] = True
                tx["deleted_updated_at"] = del_ts
                tx["updated_at"] = del_ts
        sync_path.write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")
        time.sleep(0.01)

        # Cross-platform open count drops & deleted refund case disappears
        summary_after = client.get("/api/summary?month=2026-12").json()
        assert summary_after["cross_platform_open"] < summary_before["cross_platform_open"]
        refund_after = client.get("/api/review?month=2026-12&queue=refund").json()["items"]
        assert all((c.get("original") or {}).get("id") != refund_tx_local_id for c in refund_after)

        # Deleted list endpoint shows both rows; restore one via API
        deleted_resp = client.get("/api/transactions/deleted").json()
        deleted_ids = {item["id"] for item in deleted_resp["items"]}
        assert cross_tx["local_id"] in deleted_ids
        assert refund_tx_local_id in deleted_ids

        restore_resp = client.post("/api/transactions/restore", json={"tx_id": cross_tx["local_id"]})
        assert restore_resp.status_code == 200
        summary_restored = client.get("/api/summary?month=2026-12").json()
        assert summary_restored["cross_platform_open"] == summary_before["cross_platform_open"]

        # Re-importing the original fixture revives the remaining soft-deleted row!
        _upload_fixture(client, "wechat_2026-12_demo.xlsx")
        _upload_fixture(client, "alipay_2026-12_demo.csv")
        deleted_after_reimport = client.get("/api/transactions/deleted").json()
        assert deleted_after_reimport["count"] == 0


def test_corrupt_sync_file_self_heals_and_download_merges_first(tmp_path):
    """Regression test for Fix 5: corrupt sync JSON self-heals; /api/export/sync-json merges iPhone edits first."""
    db_path = tmp_path / "ledger.sqlite"
    sync_path = tmp_path / "icloud" / "bill-workbench-sync.json"
    app = create_app(db_path=db_path, icloud_sync_path=sync_path)

    with TestClient(app) as client:
        _upload_fixture(client, "wechat_2026-12_demo.xlsx")
        assert sync_path.is_file()

        # Corrupt the sync file on disk
        sync_path.write_text("{corrupt truncated json", encoding="utf-8")

        # Refreshing Mac must self-heal and rebuild valid JSON (and keep backup)
        summary = client.get("/api/summary?month=2026-12").json()
        assert summary["transaction_count"] > 0
        rebuilt = json.loads(sync_path.read_text(encoding="utf-8"))
        assert rebuilt["schema_version"] == 1
        assert rebuilt["transaction_count"] == summary["transaction_count"]
        backups = list(sync_path.parent.glob("bill-workbench-sync.corrupt-*.json"))
        assert len(backups) == 1

        # Write a newer phone note to sync file, then download /api/export/sync-json -> must merge first!
        target = next(tx for tx in rebuilt["transactions"] if tx["direction"] == "out")
        target["user_note"] = "下载前应先合并的手机备注"
        target["note_updated_at"] = "2099-08-01T00:00:00.250Z"
        target["updated_at"] = "2099-08-01T00:00:00.250Z"
        sync_path.write_text(json.dumps(rebuilt, ensure_ascii=False, indent=2), encoding="utf-8")

        dl = client.get("/api/export/sync-json").json()
        dl_tx = next(tx for tx in dl["transactions"] if tx["id"] == target["id"])
        assert dl_tx["user_note"] == "下载前应先合并的手机备注"


def test_legacy_sync_file_without_field_timestamps_does_not_clobber_confirmed_category_or_refund(tmp_path):
    """Fix 1: legacy JSON lacking the 4 per-field timestamp keys must NOT clobber confirmed Mac category/refund."""
    db_path = tmp_path / "ledger.sqlite"
    sync_path = tmp_path / "icloud" / "bill-workbench-sync.json"
    app = create_app(db_path=db_path, icloud_sync_path=sync_path)

    with TestClient(app) as client:
        _upload_fixture(client, "wechat_2026-12_demo.xlsx")
        _upload_fixture(client, "alipay_2026-12_demo.csv")

        # Confirm refund + category on Mac
        refund_cases = client.get("/api/review?month=2026-12&queue=refund").json()["items"]
        pair_case = next(c for c in refund_cases if c.get("kind") == "pair" and c.get("original"))
        target_id = pair_case["original"]["id"]
        assert client.post("/api/review/refund", json={"action": "confirm_full", "link_id": pair_case["id"]}).status_code == 200
        assert client.post(
            "/api/review/category",
            json={"tx_id": target_id, "category": "食", "subcategory": "水果", "remember": False},
        ).status_code == 200

        # Construct a LEGACY snapshot (strip all 4 per-field timestamp keys) with newer updated_at + note only
        legacy = json.loads(sync_path.read_text(encoding="utf-8"))
        for tx in legacy["transactions"]:
            for key in ("category_updated_at", "note_updated_at", "refund_updated_at", "deleted_updated_at"):
                tx.pop(key, None)
            if tx["local_id"] == target_id:
                tx["confirmed_category"] = None
                tx["confirmed_subcategory"] = None
                tx["refund_status"] = "none"
                tx["refund_offset_cents"] = 0
                tx["user_note"] = "旧格式同步文件里的备注"
                tx["updated_at"] = "2099-09-01T00:00:00Z"
        sync_path.write_text(json.dumps(legacy, ensure_ascii=False, indent=2), encoding="utf-8")

        # Fix 3 check too: calling GET /api/summary merges the note AND immediately rewrites sync_path
        # with the unified DB state (Mac's confirmed category & refund preserved + legacy note merged)!
        client.get("/api/summary?month=2026-12")
        rewritten = json.loads(sync_path.read_text(encoding="utf-8"))
        merged_tx = next(tx for tx in rewritten["transactions"] if tx["local_id"] == target_id)
        assert merged_tx["confirmed_category"] == "食"
        assert merged_tx["confirmed_subcategory"] == "水果"
        assert merged_tx["refund_status"] == "confirmed"
        assert merged_tx["refund_offset_cents"] == merged_tx["amount_cents"]
        assert merged_tx["user_note"] == "旧格式同步文件里的备注"
        # Rewritten snapshot now has per-field timestamps immediately without waiting for another Mac write
        assert merged_tx["category_updated_at"]
        assert merged_tx["refund_updated_at"]
        assert merged_tx["note_updated_at"]


def test_restore_and_reimport_beat_future_deleted_timestamp_clock_skew(tmp_path):
    """Fix 2: restoring via API or re-import ALWAYS succeeds even if deleted_updated_at is in the future (clock skew)."""
    db_path = tmp_path / "ledger.sqlite"
    sync_path = tmp_path / "icloud" / "bill-workbench-sync.json"
    app = create_app(db_path=db_path, icloud_sync_path=sync_path)

    with TestClient(app) as client:
        _upload_fixture(client, "wechat_2026-12_demo.xlsx")
        snap = json.loads(sync_path.read_text(encoding="utf-8"))
        out_txs = [tx for tx in snap["transactions"] if tx["direction"] == "out"]
        tx_restore = out_txs[0]
        tx_reimport = out_txs[1]

        # Simulate iPhone with clock ahead (year 2099) soft-deleting both records
        future_del = "2099-12-31T23:59:59.500Z"
        for tx in snap["transactions"]:
            if tx["id"] in {tx_restore["id"], tx_reimport["id"]}:
                tx["deleted"] = True
                tx["deleted_updated_at"] = future_del
                tx["updated_at"] = future_del
        sync_path.write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")

        # Mac pulls the 2099 soft deletes
        assert client.get("/api/transactions/deleted").json()["count"] == 2

        # 1. Restore tx_restore via API -> auto-sync must NOT re-delete it!
        r = client.post("/api/transactions/restore", json={"tx_id": tx_restore["local_id"]})
        assert r.status_code == 200
        after_restore_snap = json.loads(sync_path.read_text(encoding="utf-8"))
        restored_in_json = next(tx for tx in after_restore_snap["transactions"] if tx["id"] == tx_restore["id"])
        assert restored_in_json["deleted"] is False
        assert restored_in_json["deleted_updated_at"] > future_del
        assert client.get("/api/transactions/deleted").json()["count"] == 1

        # 2. Re-import fixture -> revives tx_reimport AND auto-sync must NOT re-delete it!
        _upload_fixture(client, "wechat_2026-12_demo.xlsx")
        after_reimport_snap = json.loads(sync_path.read_text(encoding="utf-8"))
        revived_in_json = next(tx for tx in after_reimport_snap["transactions"] if tx["id"] == tx_reimport["id"])
        assert revived_in_json["deleted"] is False
        assert revived_in_json["deleted_updated_at"] > future_del
        assert client.get("/api/transactions/deleted").json()["count"] == 0
