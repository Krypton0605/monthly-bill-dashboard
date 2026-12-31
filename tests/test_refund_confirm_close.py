"""Inline confirm must close the card, transfer candidates, and recovery counts."""

import io
import sqlite3
from pathlib import Path

from openpyxl import Workbook

from scripts.repair_inline_refund_returns import format_report, run as repair_run

ROOT = Path(__file__).resolve().parents[1]


def _wechat(rows) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["交易时间", "交易类型", "交易对方", "商品", "收/支", "金额(元)", "支付方式", "当前状态", "交易单号", "商户单号", "备注"])
    for row in rows:
        sheet.append(list(row))
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _upload(client, rows, name: str):
    response = client.post("/api/import", files={"file": (name, _wechat(rows))}, data={"password": ""})
    assert response.status_code == 200, response.text


def _cases(client, month: str) -> list[dict]:
    return client.get(f"/api/review?month={month}&queue=refund").json()["items"]


def _income_cents(client, month: str) -> int:
    start, end = f"{month}-01", f"{month}-28"
    return client.get("/api/transactions", params={"start": start, "end": end, "direction": "in"}).json()["in_cents"]


def test_inline_confirm_closes_merchant_guess_and_does_not_reopen_unmatched(client):
    _upload(
        client,
        [
            ("2026-12-08 10:00:00", "商户消费", "虚构面馆", "牛肉面套餐", "支出", "100.00", "零钱", "已退款(¥30.00)", "EXP-P", "M-EXP-P", "/"),
            ("2026-12-08 18:00:00", "退款", "虚构面馆", "退款", "收入", "30.00", "零钱", "已全额退款", "RET-P", "M-RET-P", "/"),
        ],
        "partial-merchant.xlsx",
    )
    assert client.get("/api/summary?month=2026-12").json()["spending_cents"] == 10000
    inline = next(item for item in _cases(client, "2026-12") if item["kind"] == "inline")
    assert inline["method"] == "status_refund"
    confirmed = client.post("/api/review/refund", json={"action": "confirm_inline", "tx_id": inline["original"]["id"]})
    assert confirmed.status_code == 200, confirmed.text
    assert client.get("/api/summary?month=2026-12").json()["spending_cents"] == 7000
    assert _cases(client, "2026-12") == []
    returned = client.get("/api/days/2026-12-08").json()["transactions"]
    refund = next(item for item in returned if item["direction"] == "in")
    expense = next(item for item in returned if item["direction"] == "out")
    assert expense["refund_offset_cents"] == 3000
    assert expense["refund_status"] == "partial"
    assert refund["refund_status"] == "partial"
    assert _income_cents(client, "2026-12") == 0


def test_confirm_then_dismiss_unmatched_cannot_double_count(client):
    _upload(
        client,
        [
            ("2026-12-08 10:00:00", "商户消费", "虚构面馆", "牛肉面套餐", "支出", "100.00", "零钱", "已退款(¥30.00)", "EXP-D", "M-EXP-D", "/"),
            ("2026-12-08 18:00:00", "退款", "虚构面馆", "退款", "收入", "30.00", "零钱", "已全额退款", "RET-D", "M-RET-D", "/"),
        ],
        "confirm-dismiss.xlsx",
    )
    inline = next(item for item in _cases(client, "2026-12") if item["kind"] == "inline")
    refund_id = inline["refund_returns"][0]["id"]
    assert client.post("/api/review/refund", json={"action": "confirm_inline", "tx_id": inline["original"]["id"]}).status_code == 200
    spending = client.get("/api/summary?month=2026-12").json()["spending_cents"]
    income = _income_cents(client, "2026-12")
    dismissed = client.post("/api/review/refund", json={"action": "dismiss_unmatched", "tx_id": refund_id})
    assert dismissed.status_code == 400
    assert client.get("/api/summary?month=2026-12").json()["spending_cents"] == spending == 7000
    assert _income_cents(client, "2026-12") == income == 0
    assert _cases(client, "2026-12") == []


def test_transfer_same_minute_same_remark_is_suspected_not_deducted(client):
    _upload(
        client,
        [
            ("2026-12-20 10:00:05", "转账", "虚构好友丁", "转账退款", "支出", "50.00", "零钱", "支付成功", "TOUT1", "/", "晚饭AA"),
            ("2026-12-20 10:00:40", "转账", "", "转账退款", "收入", "50.00", "/", "已全额退款", "TIN1", "/", "晚饭AA"),
        ],
        "transfer-pair.xlsx",
    )
    assert client.get("/api/summary?month=2026-12").json()["spending_cents"] == 5000
    cases = _cases(client, "2026-12")
    assert len(cases) == 1
    assert cases[0]["kind"] == "pair"
    assert cases[0]["method"] == "transfer_amount_time_remark"
    assert cases[0]["original"]["order_id"] == "TOUT1"
    assert client.get("/api/summary?month=2026-12").json()["spending_cents"] == 5000
    confirmed = client.post("/api/review/refund", json={"link_id": cases[0]["id"], "action": "confirm_full"})
    assert confirmed.status_code == 200, confirmed.text
    assert client.get("/api/summary?month=2026-12").json()["spending_cents"] == 0
    assert _income_cents(client, "2026-12") == 0


def test_transfer_same_amount_different_day_is_not_paired(client):
    _upload(
        client,
        [
            ("2026-12-20 10:00:00", "转账", "虚构好友丁", "转账退款", "支出", "50.00", "零钱", "支付成功", "TOUT-DAY", "/", "晚饭AA"),
            ("2026-12-21 10:00:00", "转账", "", "转账退款", "收入", "50.00", "/", "已全额退款", "TIN-DAY", "/", "晚饭AA"),
        ],
        "transfer-other-day.xlsx",
    )
    cases = _cases(client, "2026-12")
    assert [item["kind"] for item in cases] == ["unmatched"]
    assert cases[0]["original_candidates"] == []
    assert client.get("/api/summary?month=2026-12").json()["spending_cents"] == 5000


def test_transfer_multiple_same_amount_does_not_preselect(client):
    _upload(
        client,
        [
            ("2026-12-20 10:00:00", "转账", "虚构好友丁", "转账退款", "支出", "50.00", "零钱", "支付成功", "TOUT-A", "/", "晚饭AA"),
            ("2026-12-20 10:00:10", "转账", "虚构好友戊", "转账退款", "支出", "50.00", "零钱", "支付成功", "TOUT-B", "/", "晚饭AA"),
            ("2026-12-20 10:00:20", "转账", "", "转账退款", "收入", "50.00", "/", "已全额退款", "TIN-M", "/", "晚饭AA"),
        ],
        "transfer-many.xlsx",
    )
    cases = _cases(client, "2026-12")
    assert [item["kind"] for item in cases] == ["unmatched"]
    assert cases[0]["original_unclear"] is True
    assert {row["order_id"] for row in cases[0]["original_candidates"]} == {"TOUT-A", "TOUT-B"}
    assert cases[0].get("original") is None
    assert client.get("/api/summary?month=2026-12").json()["spending_cents"] == 10000


def test_inline_confirm_does_not_bind_unique_amount_when_merchant_differs(client):
    _upload(
        client,
        [
            ("2026-12-09 10:00:00", "商户消费", "虚构面馆总店", "牛肉面", "支出", "32.00", "零钱", "已全额退款", "EXP-W", "/", "/"),
            ("2026-12-09 18:00:00", "退款", "另一名称", "退款", "收入", "32.00", "零钱", "已全额退款", "RET-W", "/", "/"),
        ],
        "weak-amount.xlsx",
    )
    inline = next(item for item in _cases(client, "2026-12") if item["kind"] == "inline")
    confirmed = client.post("/api/review/refund", json={"action": "confirm_inline", "tx_id": inline["original"]["id"]})
    assert confirmed.status_code == 200, confirmed.text
    assert client.get("/api/summary?month=2026-12").json()["spending_cents"] == 0
    refund = next(item for item in client.get("/api/days/2026-12-09").json()["transactions"] if item["direction"] == "in")
    assert refund["refund_status"] == "none"
    unmatched = [item for item in _cases(client, "2026-12") if item["kind"] == "unmatched"]
    assert len(unmatched) == 1
    assert unmatched[0]["refund"]["id"] == refund["id"]


def test_transfer_same_minute_blank_remarks_old_seventy_is_not_a_candidate(client):
    _upload(
        client,
        [
            ("2026-12-20 10:00:05", "转账", "虚构好友丁", "转账退款", "支出", "50.00", "零钱", "支付成功", "TOUT-70", "/", "/"),
            ("2026-12-20 10:00:40", "转账", "", "转账退款", "收入", "50.00", "/", "已全额退款", "TIN-70", "/", "/"),
        ],
        "transfer-blank-remarks.xlsx",
    )
    cases = _cases(client, "2026-12")
    assert [item["kind"] for item in cases] == ["unmatched"]
    assert cases[0]["original_candidates"] == []
    assert client.get("/api/summary?month=2026-12").json()["spending_cents"] == 5000


def test_transfer_return_more_than_two_minutes_early_is_not_a_candidate(client):
    _upload(
        client,
        [
            ("2026-12-20 10:03:00", "转账", "虚构好友丁", "转账退款", "支出", "50.00", "零钱", "支付成功", "TOUT-EARLY", "/", "晚饭AA"),
            ("2026-12-20 10:00:00", "转账", "", "转账退款", "收入", "50.00", "/", "已全额退款", "TIN-EARLY", "/", "晚饭AA"),
        ],
        "transfer-too-early.xlsx",
    )
    cases = _cases(client, "2026-12")
    assert [item["kind"] for item in cases] == ["unmatched"]
    assert cases[0]["original_candidates"] == []
    assert client.get("/api/summary?month=2026-12").json()["spending_cents"] == 5000


def test_transfer_return_two_minutes_early_with_score_is_suspected_not_deducted(client):
    _upload(
        client,
        [
            ("2026-12-20 10:02:00", "转账", "虚构好友丁", "转账退款", "支出", "50.00", "零钱", "支付成功", "TOUT-SKEW", "/", "晚饭AA"),
            ("2026-12-20 10:00:00", "转账", "", "转账退款", "收入", "50.00", "/", "已全额退款", "TIN-SKEW", "/", "晚饭AA"),
        ],
        "transfer-skew.xlsx",
    )
    cases = _cases(client, "2026-12")
    assert len(cases) == 1
    assert cases[0]["kind"] == "pair"
    assert cases[0]["method"] == "transfer_amount_time_remark"
    assert client.get("/api/summary?month=2026-12").json()["spending_cents"] == 5000


def test_normal_aa_receipt_is_not_a_transfer_refund_candidate(client):
    _upload(
        client,
        [
            ("2026-12-20 10:00:00", "转账", "虚构好友丁", "转账", "支出", "50.00", "零钱", "支付成功", "TOUT-AA", "/", "晚饭AA"),
            ("2026-12-20 10:00:20", "转账", "虚构好友己", "转账", "收入", "50.00", "/", "已存入零钱", "TIN-AA", "/", "晚饭AA"),
        ],
        "aa-receipt.xlsx",
    )
    assert _cases(client, "2026-12") == []
    income = client.get("/api/transactions", params={"start": "2026-12-01", "end": "2026-12-28", "direction": "in"}).json()
    row = income["transactions"][0]
    assert row["refund_candidate"] is False
    assert income["in_cents"] == 5000
    assert client.get("/api/summary?month=2026-12").json()["spending_cents"] == 5000


def test_orders_page_uses_shared_detail_rows_and_category_change(client):
    js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    html = client.get("/orders").text
    assert "app.js?v=44" in html
    assert 'id="tx-detail-dialog"' in html
    load_orders = js.split("async function loadOrders()", 1)[1].split("function shiftMonth", 1)[0]
    assert "detailModal: true" in load_orders
    assert "orderNet: true" in load_orders
    assert "function openTxDetailDialog(" in js
    assert "rowExpenseEditor(tx, detailOpts)" in js

    from pathlib import Path as P
    wechat = P(__file__).resolve().parents[1] / "fixtures" / "wechat_2026-12_demo.xlsx"
    assert client.post("/api/import", files={"file": (wechat.name, wechat.read_bytes())}).status_code == 200
    expenses = client.get("/api/transactions", params={"start": "2026-12-01", "end": "2026-12-31", "direction": "out"}).json()
    dinner = next(item for item in expenses["transactions"] if item["amount_cents"] == 7600)
    assert client.post(
        "/api/review/category",
        json={"tx_id": dinner["id"], "category": "食", "subcategory": "晚餐", "remember": False},
    ).status_code == 200
    orders = client.get("/api/category-orders", params={"month": "2026-12", "category": "食", "subcategory": "晚餐"}).json()
    assert dinner["id"] in {item["id"] for item in orders["transactions"]}
    changed = client.post(
        "/api/review/category",
        json={"tx_id": dinner["id"], "category": "食", "subcategory": "午餐", "remember": False},
    )
    assert changed.status_code == 200, changed.text
    after = client.get("/api/category-orders", params={"month": "2026-12", "category": "食", "subcategory": "晚餐"}).json()
    assert dinner["id"] not in {item["id"] for item in after["transactions"]}
    moved = client.get("/api/category-orders", params={"month": "2026-12", "category": "食", "subcategory": "午餐"}).json()
    assert dinner["id"] in {item["id"] for item in moved["transactions"]}


def _broken_inline_db(tmp_path, *, dismissed: bool) -> Path:
    from fastapi.testclient import TestClient
    from app.main import create_app

    live = tmp_path / "live"
    live.mkdir()
    db = live / "broken.sqlite"
    app = create_app(db, icloud_sync_path=tmp_path / "sync.json")
    with TestClient(app) as client:
        _upload(
            client,
            [
                ("2026-12-08 10:00:00", "商户消费", "虚构面馆", "牛肉面套餐", "支出", "100.00", "零钱", "已退款(¥30.00)", "EXP-R", "M-EXP-R", "/"),
                ("2026-12-08 18:00:00", "退款", "虚构面馆", "退款", "收入", "30.00", "零钱", "已全额退款", "RET-R", "M-RET-R", "/"),
            ],
            "repair.xlsx",
        )
    conn = sqlite3.connect(db)
    expense_id, refund_id = [row[0] for row in conn.execute("SELECT id FROM transactions ORDER BY id")]
    now = "2026-12-09T00:00:00.000Z"
    conn.execute(
        """
        UPDATE transactions
        SET refund_offset_cents = 3000, refund_match_status = 'partial', refund_candidate = 1,
            refund_match_method = 'inline_column', refund_updated_at = ?, updated_at = ?
        WHERE id = ?
        """,
        (now, now, expense_id),
    )
    if dismissed:
        conn.execute(
            """
            UPDATE transactions
            SET refund_candidate = 0, refund_match_status = 'rejected', refund_updated_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (now, now, refund_id),
        )
    conn.commit()
    conn.close()
    return db


def test_repair_script_dry_run_apply_and_second_pass_is_noop(tmp_path):
    source = _broken_inline_db(tmp_path, dismissed=False)
    backup_dir = tmp_path / "repair-out"
    dry = repair_run(source, apply=False, backup_dir=backup_dir, work_db=None)
    assert dry["mode"] == "dry-run"
    assert dry["features"]["confirmed_inline_unbound_return"] == 1
    assert dry["methods"]["merchant_close"] == 1
    assert dry["methods"]["weak_rule"] == 0
    assert dry["skipped_weak_rule"] == 0
    assert dry["changed"] == 0
    report = format_report(dry)
    assert "methods:" in report
    assert "  weak_rule: 0" in report
    assert "skipped_weak_rule: 0" in report
    assert "虚构" not in report
    assert "30.00" not in report
    source_links = sqlite3.connect(source).execute("SELECT COUNT(*) FROM refund_links").fetchone()[0]
    assert source_links == 0

    applied = repair_run(source, apply=True, backup_dir=tmp_path / "repair-apply", work_db=None)
    assert applied["changed"] >= 1
    work = Path(applied["work_db"])
    conn = sqlite3.connect(work)
    refund = conn.execute("SELECT refund_match_status, refund_candidate FROM transactions WHERE direction = 'in'").fetchone()
    links = conn.execute("SELECT status, note FROM refund_links").fetchone()
    conn.close()
    assert refund == ("partial", 1)
    assert links[0] == "partial" and links[1] == "covers_stated_refund"

    second = repair_run(work, apply=True, backup_dir=tmp_path / "repair-second", work_db=None)
    assert second["would_bind"] == 0
    assert second["changed"] == 0
    assert "虚构" not in str(dry)
    assert "30.00" not in str(dry)


def test_repair_script_restores_dismissed_return_without_counting_income(tmp_path):
    source = _broken_inline_db(tmp_path, dismissed=True)
    dry = repair_run(source, apply=False, backup_dir=tmp_path / "dismiss-dry", work_db=None)
    assert dry["features"]["confirmed_inline_then_dismissed_return"] == 1
    applied = repair_run(source, apply=True, backup_dir=tmp_path / "dismiss-apply", work_db=None)
    work = Path(applied["work_db"])
    conn = sqlite3.connect(work)
    conn.row_factory = sqlite3.Row
    refund = conn.execute("SELECT * FROM transactions WHERE direction = 'in'").fetchone()
    expense = conn.execute("SELECT * FROM transactions WHERE direction = 'out'").fetchone()
    conn.close()
    assert refund["refund_match_status"] == "partial"
    assert refund["refund_candidate"] == 1
    assert expense["refund_offset_cents"] == 3000
    assert refund["refund_updated_at"] > "2026-12-09T00:00:00.000Z"
    assert dry["methods"]["merchant_close"] == 1
    assert dry["methods"]["weak_rule"] == 0
    assert dry["skipped_weak_rule"] == 0


def test_repair_script_does_not_bind_dismissed_unique_amount_mismatch(tmp_path):
    from fastapi.testclient import TestClient
    from app.main import create_app

    live = tmp_path / "live"
    live.mkdir()
    db = live / "weak.sqlite"
    app = create_app(db, icloud_sync_path=tmp_path / "sync.json")
    with TestClient(app) as client:
        _upload(
            client,
            [
                ("2026-12-09 10:00:00", "商户消费", "虚构面馆总店", "牛肉面", "支出", "32.00", "零钱", "已全额退款", "EXP-WR", "/", "/"),
                ("2026-12-09 18:00:00", "退款", "另一名称", "退款", "收入", "32.00", "零钱", "已全额退款", "RET-WR", "/", "/"),
            ],
            "weak-repair.xlsx",
        )
    conn = sqlite3.connect(db)
    expense_id, refund_id = [row[0] for row in conn.execute("SELECT id FROM transactions ORDER BY id")]
    now = "2026-12-09T00:00:00.000Z"
    conn.execute(
        """
        UPDATE transactions
        SET refund_offset_cents = 3200, refund_match_status = 'confirmed', refund_candidate = 1,
            refund_match_method = 'inline_column', refund_updated_at = ?, updated_at = ?
        WHERE id = ?
        """,
        (now, now, expense_id),
    )
    conn.execute(
        """
        UPDATE transactions
        SET refund_candidate = 0, refund_match_status = 'rejected', refund_updated_at = ?, updated_at = ?
        WHERE id = ?
        """,
        (now, now, refund_id),
    )
    conn.commit()
    conn.close()
    dry = repair_run(db, apply=False, backup_dir=tmp_path / "weak-dry", work_db=None)
    assert dry["would_bind"] == 0
    assert dry["methods"]["weak_rule"] == 0
    assert dry["methods"]["order_id"] == 0
    assert dry["methods"]["merchant_close"] == 0
    assert dry["methods"]["transfer_score"] == 0
    assert dry["skipped_weak_rule"] == 1
    report = format_report(dry)
    assert "skipped_weak_rule: 1" in report
    assert "虚构" not in report
    assert "32.00" not in report
    applied = repair_run(db, apply=True, backup_dir=tmp_path / "weak-apply", work_db=None)
    assert applied["changed"] == 0
    assert applied["skipped_weak_rule"] == 1
    work = Path(applied["work_db"])
    assert sqlite3.connect(work).execute("SELECT COUNT(*) FROM refund_links").fetchone()[0] == 0


def _source_fingerprint(path: Path) -> tuple[int, int]:
    stat = path.stat()
    links = sqlite3.connect(path).execute("SELECT COUNT(*) FROM refund_links").fetchone()[0]
    return stat.st_mtime_ns, links


def test_repair_script_rejects_unsafe_paths_without_writing(tmp_path):
    source = _broken_inline_db(tmp_path, dismissed=False)
    before = _source_fingerprint(source)
    unsafe_cases = [
        {"backup_dir": tmp_path / "ok-out", "work_db": source},
        {"backup_dir": source.parent, "work_db": None},
        {"backup_dir": ROOT / "data" / "repair-should-not-write", "work_db": None},
        {"backup_dir": ROOT / "repair-should-not-write", "work_db": None},
        {
            "backup_dir": Path.home()
            / "Library"
            / "Application Support"
            / "local.krypton.billworkbench"
            / "repair-should-not-write",
            "work_db": None,
        },
        {"backup_dir": tmp_path / "ok-out-2", "work_db": source.parent / "work.sqlite"},
    ]
    for case in unsafe_cases:
        try:
            repair_run(source, apply=True, backup_dir=case["backup_dir"], work_db=case["work_db"])
            raise AssertionError(f"unsafe path was accepted: {case}")
        except SystemExit:
            pass
        assert _source_fingerprint(source) == before
        if case["backup_dir"] is not None:
            assert not (case["backup_dir"] / "ledger-backup.sqlite").exists()
            assert not (case["backup_dir"] / "ledger-work.sqlite").exists()
        if case["work_db"] is not None and case["work_db"] != source:
            assert not case["work_db"].exists()
    assert not (ROOT / "data" / "repair-should-not-write").exists()
    assert not (ROOT / "repair-should-not-write").exists()
    mac_dir = (
        Path.home()
        / "Library"
        / "Application Support"
        / "local.krypton.billworkbench"
        / "repair-should-not-write"
    )
    assert not mac_dir.exists()
