import io
from email.message import EmailMessage
from pathlib import Path

from openpyxl import load_workbook

from app.mailbox import looks_like_statement

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"


def _upload(client, path: Path):
    response = client.post("/api/import", files={"file": (path.name, path.read_bytes())}, data={"password": ""})
    assert response.status_code == 200, response.text
    return response.json()


def test_refund_order_pair_and_suspected_window(client):
    _upload(client, FIXTURES / "wechat_2026-12_demo.xlsx")
    _upload(client, FIXTURES / "alipay_2026-12_demo.csv")
    before = client.get("/api/summary?month=2026-12").json()
    assert before["spending_cents"] == 106040
    cases = client.get("/api/review?month=2026-12&queue=refund").json()["items"]
    paired = [item for item in cases if item["kind"] == "pair"]
    methods = {item["method"] for item in paired}
    assert "merchant_order" in methods
    assert all(item["status"] == "suspected" for item in paired)

    fruit = next(item for item in paired if item["original"]["amount_cents"] == 1680)
    confirmed = client.post("/api/review/refund", json={"link_id": fruit["id"], "action": "confirm_full"})
    assert confirmed.status_code == 200, confirmed.text
    after = client.get("/api/summary?month=2026-12").json()
    assert after["spending_cents"] == 106040 - 1680
    day = client.get("/api/days/2026-12-11").json()
    assert day["spending_cents"] == 0
    assert any(item["folded"] for item in day["transactions"])

    # A same-merchant same-amount pair without a shared order id stays suspected only.
    workbook_bytes = _tiny_wechat(
        [
            ("2026-11-05 12:00:00", "商户消费", "演示面馆", "牛肉面", "支出", "16.00", "W-ORIGIN", ""),
            ("2026-11-06 12:30:00", "退款", "演示面馆", "退款", "收入", "16.00", "W-REFUND", ""),
        ]
    )
    response = client.post("/api/import", files={"file": ("window.xlsx", workbook_bytes)}, data={"password": ""})
    assert response.status_code == 200, response.text
    november = client.get("/api/review?month=2026-11&queue=refund").json()["items"]
    window = next(item for item in november if item["kind"] == "pair" and item["method"] == "merchant_amount_window")
    rejected = client.post("/api/review/refund", json={"link_id": window["id"], "action": "reject"})
    assert rejected.status_code == 200
    still = client.get("/api/summary?month=2026-11").json()
    assert still["spending_cents"] == 1600
    pending = client.get("/api/review?month=2026-11&queue=refund").json()
    assert any(item["kind"] == "unmatched" for item in pending["items"])

    partial_book = _tiny_wechat(
        [
            ("2026-11-08 09:00:00", "商户消费", "演示药店", "感冒药", "支出", "20.00", "P-ORIGIN", "P-ORDER"),
            ("2026-11-09 09:00:00", "退款", "演示药店", "退款", "收入", "5.00", "P-REFUND", "P-ORDER"),
        ]
    )
    assert client.post("/api/import", files={"file": ("partial.xlsx", partial_book)}, data={"password": ""}).status_code == 200
    partial_cases = client.get("/api/review?month=2026-11&queue=refund").json()["items"]
    partial = next(item for item in partial_cases if item["kind"] == "pair" and item["method"] == "merchant_order" and item["refund"]["amount_cents"] == 500)
    too_full = client.post("/api/review/refund", json={"link_id": partial["id"], "action": "confirm_full"})
    assert too_full.status_code == 400
    done = client.post("/api/review/refund", json={"link_id": partial["id"], "action": "partial", "amount": "5.00"})
    assert done.status_code == 200, done.text
    november_after = client.get("/api/summary?month=2026-11").json()
    assert november_after["spending_cents"] == 1600 + 1500


def test_classic_inline_refund_stays_in_spend_until_confirmed(client):
    classic = FIXTURES / "alipay_classic_2026-11_demo.csv"
    uploaded = client.post(
        "/api/import",
        files={"file": (classic.name, classic.read_bytes())},
        data={"password": ""},
    )
    assert uploaded.status_code == 200, uploaded.text
    before = client.get("/api/summary?month=2026-11").json()
    assert before["spending_cents"] == 2850
    cases = client.get("/api/review?month=2026-11&queue=refund").json()["items"]
    inline = [item for item in cases if item["kind"] == "inline"]
    assert len(inline) == 1
    assert inline[0]["inline_refund_cents"] == 250
    assert inline[0]["original"]["merchant"] == "青石药店（演示）"
    assert inline[0]["original"]["amount_cents"] == 1250
    page = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    assert "confirm_inline" in page
    confirmed = client.post(
        "/api/review/refund",
        json={"action": "confirm_inline", "tx_id": inline[0]["original"]["id"]},
    )
    assert confirmed.status_code == 200, confirmed.text
    after = client.get("/api/summary?month=2026-11").json()
    assert after["spending_cents"] == 2600
    assert client.get("/api/review?month=2026-11&queue=refund").json()["items"] == []

    dismiss_csv = (
        "交易号,付款时间,交易对方,商品名称,金额(元),收/支,交易状态,成功退款(元)\n"
        "D202611040001,2026-11-04 10:00:01,演示店,退款演示,8.00,支出,交易成功,3.00\n"
    )
    second = client.post(
        "/api/import",
        files={"file": ("inline-dismiss.csv", dismiss_csv.encode("utf-8"))},
        data={"password": ""},
    )
    assert second.status_code == 200, second.text
    with_extra = client.get("/api/summary?month=2026-11").json()["spending_cents"]
    assert with_extra == 2600 + 800
    pending = client.get("/api/review?month=2026-11&queue=refund").json()["items"]
    extra = next(item for item in pending if item["kind"] == "inline")
    dismissed = client.post(
        "/api/review/refund",
        json={"action": "dismiss_inline", "tx_id": extra["original"]["id"]},
    )
    assert dismissed.status_code == 200, dismissed.text
    assert client.get("/api/summary?month=2026-11").json()["spending_cents"] == with_extra
    assert client.get("/api/review?month=2026-11&queue=refund").json()["items"] == []


def test_category_rule_and_side_income(client):
    _upload(client, FIXTURES / "wechat_2026-12_demo.xlsx")
    review = client.get("/api/review?month=2026-12&queue=category").json()
    bun = next(item for item in review["items"] if item["merchant"] == "青石包子铺（演示）")
    assert bun["category"] == "食"
    assert bun["subcategory"] == "早餐"
    assert bun["confidence"] > 0.5
    saved = client.post("/api/review/category", json={"tx_id": bun["id"], "category": "食", "subcategory": "早餐"})
    assert saved.status_code == 200, saved.text
    summary = client.get("/api/summary?month=2026-12").json()
    totals = {item["key"]: item["cents"] for item in summary["categories"]}
    assert totals["食"] == 950

    again = _tiny_wechat([
        ("2026-12-20 08:00:00", "商户消费", "青石包子铺（演示）", "豆浆", "支出", "6.00", "W-AGAIN", "M-AGAIN"),
    ])
    assert client.post("/api/import", files={"file": ("again.xlsx", again)}, data={"password": ""}).status_code == 200
    later = client.get("/api/days/2026-12-20").json()["transactions"][0]
    assert later["category"] == "食"
    assert later["category_origin"] == "confirmed"
    assert later["confidence"] == 0.95

    side = client.get("/api/review?month=2026-12&queue=side").json()["items"]
    assert all(item["direction"] == "in" for item in side)
    assert all(item["direction"] != "neutral" for item in side)
    transfer = next(item for item in side if item["amount_cents"] == 20000 and item["direction"] == "in")
    marked = client.post("/api/review/income", json={"tx_id": transfer["id"], "bucket": "外快", "whitelist": True})
    assert marked.status_code == 200, marked.text
    home = client.get("/api/summary?month=2026-12").json()
    assert home["side_income_cents"] == 20000
    assert home["days"][11]["side_income_cents"] == 20000
    assert client.get("/api/summary?month=2026-12").json()["side_income_cents"] == 20000


def test_export_contains_net_categories_and_pending(client):
    _upload(client, FIXTURES / "wechat_2026-12_demo.xlsx")
    _upload(client, FIXTURES / "alipay_2026-12_demo.csv")
    markdown = client.get("/api/export/markdown?month=2026-12")
    assert markdown.status_code == 200
    text = markdown.content.decode("utf-8")
    assert "支出净额：1060.40 元" in text
    assert "待审核：" in text
    assert "未分类" in text
    assert "外快" in text
    workbook = client.get("/api/export/excel?month=2026-12")
    assert workbook.status_code == 200
    book = load_workbook(io.BytesIO(workbook.content))
    assert book.sheetnames == ["每日", "分类", "外快", "余额宝收入", "说明"]
    note = {row[0].value: row[1].value for row in book["说明"].iter_rows(max_col=2)}
    assert note["支出净额（元）"] == "1060.40"
    assert note["待审核退款"] == 2


def test_imap_lists_statement_attachment_without_a_network(client, tmp_path, monkeypatch):
    assert looks_like_statement("微信支付账单", "weixin@tencent.com")
    assert not looks_like_statement("周末聚餐", "friend@example.com")
    message = EmailMessage()
    message["Subject"] = "支付宝交易流水"
    message["From"] = "service@alipay.com"
    message["Message-ID"] = "<demo-bill@example.com>"
    message.set_content("正文不必解析。")
    message.add_attachment(
        (FIXTURES / "alipay_2026-12_demo.csv").read_bytes(),
        maintype="application",
        subtype="octet-stream",
        filename="alipay_2026-12_demo.csv",
    )
    raw = message.as_bytes()

    class FakeIMAP:
        def __init__(self, settings):
            assert settings["secret"] == "app-pass"

        def login(self, username, password):
            assert password == "app-pass"
            return "OK", []

        def select(self, folder, readonly=False):
            assert readonly is True
            return "OK", [b"1"]

        def search(self, charset, criterion):
            return "OK", [b"1"]

        def fetch(self, number, what):
            return "OK", [(b"1 (RFC822 {1})", raw)]

        def logout(self):
            return "OK", []

    saved = client.post("/api/mailbox", json={
        "host": "imap.example.com",
        "port": 993,
        "security": "ssl",
        "username": "demo@example.com",
        "secret": "app-pass",
        "folder": "INBOX",
    })
    assert saved.status_code == 200, saved.text
    assert saved.json()["has_secret"] is True
    assert "secret" not in saved.json()
    monkeypatch.setattr("app.main.scan_mailbox", _scan_with(FakeIMAP))
    # The route closes over scan_mailbox imported in main, so patch that binding.
    import app.main as main_module
    main_module.scan_mailbox = lambda conn, db_path, client_factory=None: __import__("app.mailbox", fromlist=["scan_mailbox"]).scan_mailbox(conn, db_path, FakeIMAP)
    scanned = client.post("/api/mailbox/scan")
    assert scanned.status_code == 200, scanned.text
    assert scanned.json()["new_attachments"] == 1
    pending = scanned.json()["pending"]
    assert pending[0]["filename"] == "alipay_2026-12_demo.csv"
    imported = client.post("/api/mailbox/import", json={"id": pending[0]["id"], "password": ""})
    assert imported.status_code == 200, imported.text
    assert imported.json()["inserted_count"] == 15
    assert client.get("/api/mailbox/pending").json()["items"] == []


def _scan_with(factory):
    def _inner(conn, db_path, client_factory=None):
        from app.mailbox import scan_mailbox
        return scan_mailbox(conn, db_path, factory)
    return _inner


def _tiny_wechat(rows):
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["交易时间", "交易类型", "交易对方", "商品", "收/支", "金额(元)", "支付方式", "当前状态", "交易单号", "商户单号", "备注"])
    for when, kind, merchant, product, direction, amount, order_id, merchant_order in rows:
        sheet.append([when, kind, merchant, product, direction, amount, "零钱", "支付成功" if direction == "支出" else "已全额退款", order_id, merchant_order, "/"])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()

def test_readme_mailbox_is_optional_read_only_scanning():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "也不读取邮箱" not in readme
    intro, _, rest = readme.partition("这一版可以")
    assert "只读" in intro and "邮箱" in intro
    assert "只读扫描邮箱" in rest
    assert "邮箱是可选的" in rest
    assert "没有邮箱也可以一直用手动上传" in rest


def test_importing_the_app_does_not_create_a_database(tmp_path):
    import os
    import subprocess
    import sys

    database = tmp_path / "import-side-effect.sqlite"
    completed = subprocess.run(
        [sys.executable, "-c", "import app.main"],
        cwd=ROOT,
        env={**os.environ, "WORKBENCH_DB": str(database)},
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
    assert not database.exists()


def test_server_stays_on_loopback_and_rejects_foreign_writes(client):
    import pytest

    from app.__main__ import parse_server_args

    assert parse_server_args(["--host", "127.0.0.1"]).host == "127.0.0.1"
    assert parse_server_args(["--host", "localhost"]).host == "localhost"
    assert parse_server_args([]).host == "127.0.0.1"
    with pytest.raises(SystemExit):
        parse_server_args(["--host", "0.0.0.0"])
    with pytest.raises(SystemExit):
        parse_server_args(["--host", "192.168.1.20"])

    foreign = client.post("/api/shutdown", headers={"Origin": "https://evil.example"})
    assert foreign.status_code == 403
    local = client.post("/api/shutdown", headers={"Origin": "http://127.0.0.1:8765"})
    assert local.status_code == 400
    untouched = client.post("/api/shutdown")
    assert untouched.status_code == 400
    assert client.get("/api/health", headers={"Origin": "https://evil.example"}).status_code == 200


def test_mailbox_secret_leaves_sqlite_and_plaintext_imap_is_rejected(client, tmp_path):
    import sqlite3
    import stat

    rejected = client.post(
        "/api/mailbox",
        json={
            "host": "imap.example.com",
            "port": 993,
            "security": "none",
            "username": "demo@example.com",
            "secret": "should-not-save",
            "folder": "INBOX",
        },
    )
    assert rejected.status_code == 400
    assert "SSL" in rejected.json()["detail"]
    assert "不加密" not in client.get("/settings").text

    saved = client.post(
        "/api/mailbox",
        json={
            "host": "imap.example.com",
            "port": 993,
            "security": "ssl",
            "username": "demo@example.com",
            "secret": "app-pass",
            "folder": "INBOX",
        },
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["has_secret"] is True
    assert "secret" not in saved.json()
    db = tmp_path / "ledger.sqlite"
    conn = sqlite3.connect(db)
    stored = conn.execute("SELECT secret FROM mailbox_settings WHERE id = 1").fetchone()[0]
    conn.close()
    assert stored == "stored-in-mailbox-secret"
    assert "app-pass" not in stored
    secret_path = tmp_path / "mailbox-secret"
    assert secret_path.read_text(encoding="utf-8") == "app-pass"
    assert stat.S_IMODE(secret_path.stat().st_mode) == 0o600

    conn = sqlite3.connect(db)
    conn.execute("UPDATE mailbox_settings SET secret = ? WHERE id = 1", ("legacy-code",))
    conn.commit()
    conn.close()
    secret_path.unlink()
    loaded = client.get("/api/mailbox")
    assert loaded.json()["has_secret"] is True
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT secret FROM mailbox_settings WHERE id = 1").fetchone()[0] == "stored-in-mailbox-secret"
    conn.close()
    assert secret_path.read_text(encoding="utf-8") == "legacy-code"


def test_partial_refund_cannot_exceed_the_refund_itself(client):
    book = _tiny_wechat(
        [
            ("2026-11-08 09:00:00", "商户消费", "演示药店", "感冒药", "支出", "100.00", "CAP-ORIGIN", "CAP-ORDER"),
            ("2026-11-09 09:00:00", "退款", "演示药店", "退款", "收入", "30.00", "CAP-REFUND", "CAP-ORDER"),
        ]
    )
    assert client.post("/api/import", files={"file": ("cap.xlsx", book)}, data={"password": ""}).status_code == 200
    cases = client.get("/api/review?month=2026-11&queue=refund").json()["items"]
    pair = next(item for item in cases if item["kind"] == "pair" and item["refund"]["amount_cents"] == 3000)
    too_much = client.post(
        "/api/review/refund",
        json={"link_id": pair["id"], "action": "partial", "amount": "90.00"},
    )
    assert too_much.status_code == 400
    assert "退回" in too_much.json()["detail"]
    assert client.get("/api/summary?month=2026-11").json()["spending_cents"] == 10000
    accepted = client.post(
        "/api/review/refund",
        json={"link_id": pair["id"], "action": "partial", "amount": "30.00"},
    )
    assert accepted.status_code == 200, accepted.text
    assert client.get("/api/summary?month=2026-11").json()["spending_cents"] == 7000


def test_same_named_attachments_in_one_second_stay_separate(tmp_path, monkeypatch):
    from app.db import init_db, session
    from app import mailbox

    db = tmp_path / "mail.sqlite"
    init_db(db)
    monkeypatch.setattr(mailbox, "utc_now", lambda: "2026-12-10T17:16:23Z")
    with session(db) as conn:
        assert mailbox._remember(
            conn, db, "<one@example.com>", "1", "支付宝账单", "service@alipay.com", "", "bill.csv", b"first-file"
        )
        assert mailbox._remember(
            conn, db, "<two@example.com>", "2", "支付宝账单", "service@alipay.com", "", "bill.csv", b"second-file"
        )
        rows = conn.execute("SELECT id, filename, stored_path FROM mail_imports ORDER BY id").fetchall()
        assert len(rows) == 2
        assert rows[0]["stored_path"] != rows[1]["stored_path"]
        assert rows[0]["filename"] == rows[1]["filename"] == "bill.csv"
        name_a, data_a = mailbox.pending_file(conn, db, int(rows[0]["id"]))
        name_b, data_b = mailbox.pending_file(conn, db, int(rows[1]["id"]))
    assert (name_a, data_a) == ("bill.csv", b"first-file")
    assert (name_b, data_b) == ("bill.csv", b"second-file")


def test_living_allowance_leaves_queue_and_is_not_side_income(client):
    _upload(client, FIXTURES / "wechat_2026-12_demo.xlsx")
    review = client.get("/api/review?month=2026-12&queue=side").json()
    assert "收入默认待定" in review["note"]
    assert "只有确认成外快" in review["note"]
    assert "确认成生活费或余额宝收入的不算外快" in review["note"]
    assert "中性交易" in review["note"]
    before = client.get("/api/summary?month=2026-12").json()
    transfer = next(item for item in review["items"] if item["amount_cents"] == 20000 and item["direction"] == "in")
    saved = client.post(
        "/api/review/income",
        json={"tx_id": transfer["id"], "bucket": "生活费", "whitelist": True},
    )
    assert saved.status_code == 200, saved.text
    home = client.get("/api/summary?month=2026-12").json()
    assert home["side_income_cents"] == 0
    assert home["side_income"] == []
    assert home["spending_cents"] == before["spending_cents"]
    day = next(item for item in home["days"] if item["date"] == "2026-12-12")
    assert day["side_income_cents"] == 0
    remaining = client.get("/api/review?month=2026-12&queue=side").json()["items"]
    assert all(item["id"] != transfer["id"] for item in remaining)

    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["交易时间", "交易类型", "交易对方", "商品", "收/支", "金额(元)", "支付方式", "当前状态", "交易单号", "商户单号", "备注"])
    sheet.append(["2026-12-21 09:00:00", "转账", "演示好友甲", "转账", "收入", "80.00", "零钱", "已存入零钱", "W-LIFE", "/", "/"])
    buffer = io.BytesIO()
    workbook.save(buffer)
    imported = client.post("/api/import", files={"file": ("life.xlsx", buffer.getvalue())}, data={"password": ""})
    assert imported.status_code == 200, imported.text
    day21 = client.get("/api/days/2026-12-21").json()
    assert day21["side_income_cents"] == 0
    txn = day21["transactions"][0]
    assert txn["income_bucket"] == "生活费"
    assert txn["income_bucket_origin"] == "confirmed"
    after_queue = client.get("/api/review?month=2026-12&queue=side").json()["items"]
    assert all(item["id"] != txn["id"] for item in after_queue)
    assert client.get("/api/summary?month=2026-12").json()["side_income_cents"] == 0
