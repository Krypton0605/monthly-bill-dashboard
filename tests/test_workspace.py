import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from app.constants import BUILTIN_RULES, SUB_TO_MAJOR
from app.main import create_app

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"
WECHAT = FIXTURES / "wechat_2026-12_demo.xlsx"
ALIPAY = FIXTURES / "alipay_2026-12_demo.csv"


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "ledger.sqlite")
    with TestClient(app) as test_client:
        yield test_client


def _upload(client, path: Path, password: str = ""):
    return client.post(
        "/api/import",
        files={"file": (path.name, path.read_bytes())},
        data={"password": password},
    )


def test_rules_match_taxonomy():
    for rule in BUILTIN_RULES:
        _pattern, category, subcategory, _priority = rule[:4]
        assert SUB_TO_MAJOR[subcategory] == category


def test_schema_keeps_later_tables(client):
    import sqlite3

    db_path = client.app.state.db_path
    conn = sqlite3.connect(db_path)
    names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    conn.close()
    assert {"transactions", "import_batches", "merchant_rules", "counterparty_whitelist", "suspected_duplicates"} <= names


def test_import_fixtures_fill_month_and_dedup(client):
    wechat = _upload(client, WECHAT)
    assert wechat.status_code == 200, wechat.text
    assert wechat.json()["inserted_count"] == 22
    alipay = _upload(client, ALIPAY)
    assert alipay.status_code == 200, alipay.text
    assert alipay.json()["inserted_count"] == 15
    assert alipay.json()["cross_platform_flags"] == 1

    summary = client.get("/api/summary?month=2026-12")
    assert summary.status_code == 200
    body = summary.json()
    assert body["transaction_count"] == 37
    assert body["spending_cents"] == 106040
    assert body["side_income_cents"] == 0
    totals = {item["key"]: item["cents"] for item in body["categories"]}
    assert totals["未分类"] == 106040
    assert totals["衣"] == 0
    assert body["review"]["refund"] == 2
    assert body["review"]["side"] == 4
    assert body["review"]["total"] == sum(body["review"][name] for name in ("refund", "category", "side"))
    assert body["cross_platform_open"] == 1
    assert body["side_income"] == []
    day_one = next(item for item in body["days"] if item["date"] == "2026-12-01")
    assert day_one["spending_cents"] == 3450
    assert day_one["side_income_cents"] == 0
    bookstore = next(item for item in body["days"] if item["date"] == "2026-12-15")
    assert bookstore["spending_cents"] == 17200

    again = _upload(client, WECHAT)
    assert again.status_code == 200
    assert again.json()["inserted_count"] == 0
    assert again.json()["duplicate_count"] == 22
    assert "没有写入新记录" in again.json()["message"]
    assert client.get("/api/summary?month=2026-12").json()["transaction_count"] == 37


def test_neutral_rows_are_excluded_and_generic_category_is_not_forced(client):
    _upload(client, WECHAT)
    _upload(client, ALIPAY)
    recharge = client.get("/api/days/2026-12-16").json()
    assert recharge["spending_cents"] == 0
    assert recharge["transactions"] == []
    generic = client.get("/api/days/2026-12-08").json()
    row = generic["transactions"][0]
    assert row["platform_category"] == "消费"
    assert row["category"] is None
    assert row["counts_as_spending"] is True
    review = client.get("/api/review?month=2026-12&queue=category").json()
    merchants = {item["merchant"] for item in review["items"]}
    assert "不明商户ABC（演示）" in merchants
    assert "青石包子铺（演示）" in merchants


def test_cross_platform_window_does_not_delete(client, tmp_path):
    def wechat(when, amount, order_id):
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(["交易时间", "交易类型", "交易对方", "商品", "收/支", "金额(元)", "支付方式", "当前状态", "交易单号", "商户单号", "备注"])
        sheet.append([when, "商户消费", "演示", "演示", "支出", amount, "零钱", "支付成功", order_id, "M", "/"])
        buffer = io.BytesIO()
        workbook.save(buffer)
        return buffer.getvalue()

    def alipay(when, amount, order_id):
        text = (
            "说明\n"
            "交易时间,交易分类,交易对方,对方账号,商品说明,收/支,金额,收/付款方式,交易状态,交易订单号,商家订单号,备注\n"
            f"{when},消费,演示,,演示,支出,{amount},余额,交易成功,{order_id},,\n"
        )
        return text.encode("utf-8")

    files = {
        "near_w": wechat("2026-11-02 10:00:00", "5.00", "W-NEAR"),
        "near_a": alipay("2026-11-02 10:00:40", "5.00", "A-NEAR"),
        "far_a": alipay("2026-11-02 12:00:00", "5.00", "A-FAR"),
    }
    for name, payload in files.items():
        response = client.post("/api/import", files={"file": (f"{name}.csv" if name.endswith("a") else f"{name}.xlsx", payload)}, data={"password": ""})
        assert response.status_code == 200, response.text
    summary = client.get("/api/summary?month=2026-11").json()
    assert summary["cross_platform_open"] == 1
    assert summary["transaction_count"] == 3
    day = client.get("/api/days/2026-11-02").json()
    flagged = [item for item in day["transactions"] if item["cross_platform"]]
    assert len(flagged) == 2
    assert summary["spending_cents"] == 1500


def test_zip_password_and_wrong_password(client):
    archive = (FIXTURES / "wechat_2026-12_demo.zip").read_bytes()
    wrong = client.post(
        "/api/import",
        files={"file": ("bill.zip", archive)},
        data={"password": "000000"},
    )
    assert wrong.status_code == 400
    assert "密码" in wrong.json()["detail"]
    missing = client.post(
        "/api/import",
        files={"file": ("bill.zip", archive)},
        data={"password": ""},
    )
    assert missing.status_code == 400
    assert "密码" in missing.json()["detail"] or "解压" in missing.json()["detail"]
    right = client.post(
        "/api/import",
        files={"file": ("bill.zip", archive)},
        data={"password": "246810"},
    )
    assert right.status_code == 200, right.text
    assert right.json()["inserted_count"] == 22
    duplicate = client.post(
        "/api/import",
        files={"file": (WECHAT.name, WECHAT.read_bytes())},
        data={"password": ""},
    )
    assert duplicate.json()["duplicate_count"] == 22


def test_wrong_file_type(client):
    response = client.post(
        "/api/import",
        files={"file": ("note.txt", "你好，这不是账单".encode("utf-8"))},
        data={"password": ""},
    )
    assert response.status_code == 400
    assert response.json()["detail"]


def test_income_buckets_include_living_allowance():
    from app.constants import INCOME_BUCKETS

    assert INCOME_BUCKETS == (
        "待定",
        "人情往来",
        "退款或AA冲减",
        "外快",
        "生活费",
        "余额宝收入",
        "内部转账/还款",
    )


def test_income_bucket_migration_keeps_rows_and_allows_living_allowance(tmp_path):
    import sqlite3

    from app.constants import INCOME_BUCKETS
    from app.db import SCHEMA_PATH, init_db

    db = tmp_path / "legacy.sqlite"
    old_in = "IN ('待定', '人情往来', '退款或AA冲减', '外快', '内部转账/还款')"
    new_in = "IN (" + ", ".join(f"'{bucket}'" for bucket in INCOME_BUCKETS) + ")"
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    assert schema.count(new_in) == 3
    legacy = schema.replace(new_in, old_in)
    assert "生活费" not in legacy

    conn = sqlite3.connect(db)
    conn.executescript(legacy)
    now = "2026-12-01T00:00:00Z"
    conn.execute(
        """
        INSERT INTO import_batches (
            platform, layout, filename, file_sha256, imported_at,
            parsed_count, inserted_count, duplicate_count
        ) VALUES ('wechat', 'excel', 'old.xlsx', 'abc', ?, 2, 2, 0)
        """,
        (now,),
    )
    batch_id = conn.execute("SELECT id FROM import_batches").fetchone()[0]
    conn.execute(
        """
        INSERT INTO transactions (
            platform, transacted_at, merchant, description, amount_cents, direction,
            suggested_income_bucket, confirmed_income_bucket, import_batch_id,
            dedup_fingerprint, created_at, updated_at
        ) VALUES (?, '2026-11-02 10:00:00', '家里', '生活费', 300000, 'in', '待定', NULL, ?, 'fp-1', ?, ?)
        """,
        ("wechat", batch_id, now, now),
    )
    conn.execute(
        """
        INSERT INTO transactions (
            platform, transacted_at, merchant, description, amount_cents, direction,
            suggested_income_bucket, confirmed_income_bucket, import_batch_id,
            dedup_fingerprint, created_at, updated_at
        ) VALUES (?, '2026-11-03 10:00:00', '演示好友甲', '转账', 20000, 'in', '外快', '外快', ?, 'fp-2', ?, ?)
        """,
        ("wechat", batch_id, now, now),
    )
    conn.execute(
        """
        INSERT INTO counterparty_whitelist (counterparty, platform, income_bucket, note, created_at)
        VALUES ('演示好友甲', NULL, '外快', '', ?)
        """,
        (now,),
    )
    conn.commit()
    first_id = conn.execute("SELECT id FROM transactions WHERE merchant='家里'").fetchone()[0]
    try:
        conn.execute("UPDATE transactions SET confirmed_income_bucket='生活费' WHERE id=?", (first_id,))
        conn.commit()
        raise AssertionError("旧约束应该拒绝生活费")
    except sqlite3.IntegrityError:
        conn.rollback()
    tx_count = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    batch_count = conn.execute("SELECT COUNT(*) FROM import_batches").fetchone()[0]
    whitelist_count = conn.execute("SELECT COUNT(*) FROM counterparty_whitelist").fetchone()[0]
    conn.commit()
    conn.close()

    init_db(db)

    conn = sqlite3.connect(db)
    assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == tx_count
    assert conn.execute("SELECT COUNT(*) FROM import_batches").fetchone()[0] == batch_count
    assert conn.execute("SELECT COUNT(*) FROM counterparty_whitelist").fetchone()[0] == whitelist_count
    rows = list(
        conn.execute(
            "SELECT merchant, suggested_income_bucket, confirmed_income_bucket FROM transactions ORDER BY id"
        )
    )
    assert rows[0][0] == "家里"
    assert rows[0][1] == "待定"
    assert rows[0][2] is None
    assert rows[1] == ("演示好友甲", "外快", "外快")
    assert conn.execute(
        "SELECT income_bucket FROM counterparty_whitelist WHERE counterparty='演示好友甲'"
    ).fetchone()[0] == "外快"
    conn.execute("UPDATE transactions SET confirmed_income_bucket='生活费' WHERE merchant='家里'")
    conn.execute("UPDATE counterparty_whitelist SET income_bucket='生活费' WHERE counterparty='演示好友甲'")
    conn.execute(
        """
        INSERT INTO counterparty_whitelist (counterparty, platform, income_bucket, note, created_at)
        VALUES ('家长', NULL, '生活费', '', ?)
        """,
        (now,),
    )
    conn.commit()
    conn.close()

    init_db(db)
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == tx_count
    assert conn.execute("SELECT confirmed_income_bucket FROM transactions WHERE merchant='家里'").fetchone()[0] == "生活费"
    sqls = [
        row[0]
        for row in conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name IN ('transactions', 'counterparty_whitelist')"
        )
    ]
    assert len(sqls) == 2
    assert all("生活费" in sql for sql in sqls)
    assert all("余额宝收入" in sql for sql in sqls)
    conn.close()


def test_taxonomy_includes_water_metro_train_taxi_not_traffic():
    from app.constants import ALIPAY_CATEGORY_MAP, BUILTIN_RULES, DEFAULT_SUB, SUBCATEGORIES, SUB_TO_MAJOR

    assert "交通" not in SUBCATEGORIES
    assert SUB_TO_MAJOR["水"] == "食"
    assert SUB_TO_MAJOR["水费"] == "住"
    assert SUB_TO_MAJOR["地铁"] == "行"
    assert SUB_TO_MAJOR["火车"] == "行"
    assert SUB_TO_MAJOR["打车"] == "行"
    assert "行" not in DEFAULT_SUB
    assert "交通出行" not in ALIPAY_CATEGORY_MAP
    assert "爱车养车" not in ALIPAY_CATEGORY_MAP
    by_pattern = {rule[0]: (rule[1], rule[2]) for rule in BUILTIN_RULES}
    assert by_pattern["水费"] == ("住", "水费")
    assert by_pattern["矿泉水"] == ("食", "水")
    assert "水" not in by_pattern  # bare 水 would false-positive 水果/水费
    assert by_pattern["滴滴"] == ("行", "打车")
    assert by_pattern["打车"] == ("行", "打车")
    assert "公交" not in by_pattern
    assert "加油" not in by_pattern
    assert "停车" not in by_pattern
    assert "公共交通" not in by_pattern
    assert "高德" not in by_pattern
    assert "美团" not in by_pattern
    assert "饿了么" not in by_pattern
    assert "苹果" not in by_pattern
    assert by_pattern["Apple Store"] == ("其他", "数码")
    assert by_pattern["上海公共交通卡股份有限公司"] == ("行", "地铁")
    assert by_pattern["高德打车"] == ("行", "打车")


def test_yuebao_income_auto_confirms_and_neutrals_skip_review(client, tmp_path):
    body = (
        "支付宝交易记录明细查询\n"
        "----------------------支付宝（中国）网络技术有限公司 电子客户回单----------------------\n"
        "交易时间,交易分类,交易对方,对方账号,商品说明,收/支,金额,收/付款方式,交易状态,交易订单号,商家订单号,备注\n"
        "2026/12/03 08:00:00,投资理财,余额宝,,收益发放,收入,1.23,余额宝,交易成功,YUEBAO20261203001,,\n"
        "2026/12/03 09:00:00,消费,演示早餐店,,豆浆,支出,8.00,余额宝,交易成功,PAY20261203001,MA1,\n"
        "2026/12/03 10:00:00,转账,余额宝,,转入余额宝,不计收支,50.00,余额,交易成功,NEU20261203001,,\n"
        "2026/12/03 11:00:00,转账,演示好友,,转账,收入,20.00,余额,交易成功,IN20261203001,,\n"
    )
    uploaded = client.post(
        "/api/import",
        files={"file": ("yuebao.csv", body.encode("utf-8"))},
        data={"password": ""},
    )
    assert uploaded.status_code == 200, uploaded.text
    summary = client.get("/api/summary?month=2026-12").json()
    assert summary["yuebao_income_cents"] == 123
    assert summary["side_income_cents"] == 0
    assert len(summary["yuebao_income"]) == 1
    day = client.get("/api/days/2026-12-03").json()
    assert day["side_income_cents"] == 0
    by_order = {item["order_id"]: item for item in day["transactions"]}
    assert by_order["YUEBAO20261203001"]["income_bucket"] == "余额宝收入"
    assert by_order["YUEBAO20261203001"]["income_bucket_origin"] == "confirmed"
    assert by_order["PAY20261203001"]["direction"] == "out"
    assert by_order["PAY20261203001"]["counts_as_spending"] is True
    assert "NEU20261203001" not in by_order
    import sqlite3

    conn = sqlite3.connect(tmp_path / "ledger.sqlite")
    neutral = conn.execute(
        "SELECT id, direction FROM transactions WHERE order_id = ?",
        ("NEU20261203001",),
    ).fetchone()
    conn.close()
    assert neutral is not None
    assert neutral[1] == "neutral"
    side = client.get("/api/review?month=2026-12&queue=side").json()
    ids = {item["id"] for item in side["items"]}
    assert by_order["YUEBAO20261203001"]["id"] not in ids
    assert neutral[0] not in ids
    assert by_order["IN20261203001"]["id"] in ids
    rejected = client.post(
        "/api/review/income",
        json={"tx_id": neutral[0], "bucket": "内部转账/还款", "whitelist": False},
    )
    assert rejected.status_code == 400
    assert "中性" in rejected.json()["detail"]


def test_taxi_and_water_rules_and_no_bare_water(client):
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["交易时间", "交易类型", "交易对方", "商品", "收/支", "金额(元)", "支付方式", "当前状态", "交易单号", "商户单号", "备注"])
    sheet.append(["2026-12-04 08:00:00", "商户消费", "滴滴出行", "快车", "支出", "18.00", "零钱", "支付成功", "TAXI1", "M1", "/"])
    sheet.append(["2026-12-04 09:00:00", "商户消费", "演示便利店", "矿泉水", "支出", "2.00", "零钱", "支付成功", "WATER1", "M2", "/"])
    sheet.append(["2026-12-04 10:00:00", "商户消费", "自来水公司", "十一月水费", "支出", "30.00", "零钱", "支付成功", "FEE1", "M3", "/"])
    sheet.append(["2026-12-04 11:00:00", "商户消费", "水果捞", "水果杯", "支出", "12.00", "零钱", "支付成功", "FRUIT1", "M4", "/"])
    buffer = io.BytesIO()
    workbook.save(buffer)
    assert client.post("/api/import", files={"file": ("rules.xlsx", buffer.getvalue())}, data={"password": ""}).status_code == 200
    day = client.get("/api/days/2026-12-04").json()
    by_order = {item["order_id"]: item for item in day["transactions"]}
    assert (by_order["TAXI1"]["category"], by_order["TAXI1"]["subcategory"]) == ("行", "打车")
    assert (by_order["WATER1"]["category"], by_order["WATER1"]["subcategory"]) == ("食", "水")
    assert (by_order["FEE1"]["category"], by_order["FEE1"]["subcategory"]) == ("住", "水费")
    assert (by_order["FRUIT1"]["category"], by_order["FRUIT1"]["subcategory"]) == ("食", "水果")


def test_subcategory_migration_clears_traffic_and_keeps_rows(tmp_path):
    import sqlite3

    from app.db import SCHEMA_PATH, _OLD_SUBCATEGORY_IN, init_db

    db = tmp_path / "legacy_sub.sqlite"
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    legacy = schema
    legacy = legacy.replace(
        "OR length(trim(suggested_subcategory)) > 0",
        "OR suggested_subcategory " + _OLD_SUBCATEGORY_IN,
    )
    legacy = legacy.replace(
        "OR length(trim(confirmed_subcategory)) > 0",
        "OR confirmed_subcategory " + _OLD_SUBCATEGORY_IN,
    )
    legacy = legacy.replace(
        "subcategory TEXT NOT NULL CHECK (length(trim(subcategory)) > 0)",
        "subcategory TEXT NOT NULL CHECK (subcategory " + _OLD_SUBCATEGORY_IN + ")",
    )
    assert "'交通'" in legacy
    assert "'地铁'" not in legacy
    assert "length(trim(suggested_subcategory))" not in legacy
    # income CHECKs in current schema already include 余额宝收入; keep them so only subcategory is old
    conn = sqlite3.connect(db)
    conn.executescript(legacy)
    now = "2026-12-01T00:00:00Z"
    conn.execute(
        """
        INSERT INTO import_batches (
            platform, layout, filename, file_sha256, imported_at,
            parsed_count, inserted_count, duplicate_count
        ) VALUES ('wechat', 'excel', 'old.xlsx', 'abc', ?, 3, 3, 0)
        """,
        (now,),
    )
    batch_id = conn.execute("SELECT id FROM import_batches").fetchone()[0]
    conn.execute(
        """
        INSERT INTO transactions (
            platform, transacted_at, merchant, description, amount_cents, direction,
            suggested_category, suggested_subcategory, confirmed_category, confirmed_subcategory,
            import_batch_id, dedup_fingerprint, created_at, updated_at
        ) VALUES ('wechat', '2026-11-02 10:00:00', '地铁公司', '地铁', 500, 'out', '行', '交通', '行', '交通', ?, 'fp-sub-1', ?, ?)
        """,
        (batch_id, now, now),
    )
    conn.execute(
        """
        INSERT INTO transactions (
            platform, transacted_at, merchant, description, amount_cents, direction,
            suggested_category, suggested_subcategory, confirmed_category, confirmed_subcategory,
            import_batch_id, dedup_fingerprint, created_at, updated_at
        ) VALUES ('wechat', '2026-11-03 10:00:00', '自来水公司', '十一月水费', 3000, 'out', '住', '住房', '住', '住房', ?, 'fp-sub-2', ?, ?)
        """,
        (batch_id, now, now),
    )
    conn.execute(
        """
        INSERT INTO transactions (
            platform, transacted_at, merchant, description, amount_cents, direction,
            suggested_category, suggested_subcategory, confirmed_category, confirmed_subcategory,
            import_batch_id, dedup_fingerprint, created_at, updated_at
        ) VALUES ('wechat', '2026-11-04 10:00:00', '房东', '房租', 200000, 'out', '住', '住房', '住', '住房', ?, 'fp-sub-3', ?, ?)
        """,
        (batch_id, now, now),
    )
    conn.execute(
        """
        INSERT INTO merchant_rules
            (pattern, match_type, category, subcategory, platform, priority, source, enabled, created_at)
        VALUES ('公交', 'contains', '行', '交通', NULL, 70, 'builtin', 1, ?)
        """,
        (now,),
    )
    conn.commit()
    before = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    conn.close()

    init_db(db)
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == before
    traffic = conn.execute(
        "SELECT confirmed_category, confirmed_subcategory, suggested_category, suggested_subcategory FROM transactions WHERE dedup_fingerprint='fp-sub-1'"
    ).fetchone()
    # confirmed 交通 cleared; suggestion may refresh to 行/地铁 via the 地铁 keyword.
    assert traffic[0] is None and traffic[1] is None
    assert traffic[2:] == ("行", "地铁")
    water = conn.execute(
        "SELECT confirmed_category, confirmed_subcategory FROM transactions WHERE dedup_fingerprint='fp-sub-2'"
    ).fetchone()
    assert water == ("住", "水费")
    rent = conn.execute(
        "SELECT confirmed_category, confirmed_subcategory FROM transactions WHERE dedup_fingerprint='fp-sub-3'"
    ).fetchone()
    assert rent == ("住", "住房")
    assert conn.execute("SELECT COUNT(*) FROM merchant_rules WHERE subcategory='交通'").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM merchant_rules WHERE pattern='滴滴' AND subcategory='打车'").fetchone()[0] == 1
    sqls = [
        row[0]
        for row in conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name IN ('transactions', 'merchant_rules')"
        )
    ]
    assert all("length(trim(" in sql and "'交通'" not in sql for sql in sqls)
    conn.close()


def test_confirmed_water_and_yuebao_survive_reinit(tmp_path):
    """A confirmed 住房 or 内部转账/待定 must still be there after init_db runs again."""
    import sqlite3

    from app.db import init_db

    db = tmp_path / "kept.sqlite"
    init_db(db)
    conn = sqlite3.connect(db)
    now = "2026-12-01T00:00:00Z"
    conn.execute(
        """
        INSERT INTO import_batches (
            platform, layout, filename, file_sha256, imported_at,
            parsed_count, inserted_count, duplicate_count
        ) VALUES ('alipay', 'alipay_app', 'kept.csv', 'kept', ?, 3, 3, 0)
        """,
        (now,),
    )
    batch_id = conn.execute("SELECT id FROM import_batches").fetchone()[0]
    conn.execute(
        """
        INSERT INTO transactions (
            platform, transacted_at, merchant, description, amount_cents, direction,
            suggested_category, suggested_subcategory, confirmed_category, confirmed_subcategory,
            import_batch_id, dedup_fingerprint, created_at, updated_at
        ) VALUES (
            'wechat', '2026-11-03 10:00:00', '自来水公司', '十一月水费', 3000, 'out',
            '住', '住房', '住', '住房', ?, 'fp-keep-water', ?, ?
        )
        """,
        (batch_id, now, now),
    )
    conn.execute(
        """
        INSERT INTO transactions (
            platform, transacted_at, merchant, description, amount_cents, direction,
            suggested_income_bucket, confirmed_income_bucket, import_batch_id,
            dedup_fingerprint, created_at, updated_at
        ) VALUES
            ('alipay', '2026-11-04 08:00:00', '余额宝', '收益发放', 123, 'in', '内部转账/还款', '内部转账/还款', ?, 'fp-keep-transfer', ?, ?),
            ('alipay', '2026-11-05 08:00:00', '余额宝', '收益发放', 45, 'in', '待定', '待定', ?, 'fp-keep-pending', ?, ?)
        """,
        (batch_id, now, now, batch_id, now, now),
    )
    conn.commit()
    conn.close()

    init_db(db)
    init_db(db)

    conn = sqlite3.connect(db)
    water = conn.execute(
        "SELECT confirmed_category, confirmed_subcategory FROM transactions WHERE dedup_fingerprint='fp-keep-water'"
    ).fetchone()
    transfer = conn.execute(
        "SELECT confirmed_income_bucket FROM transactions WHERE dedup_fingerprint='fp-keep-transfer'"
    ).fetchone()[0]
    pending = conn.execute(
        "SELECT confirmed_income_bucket FROM transactions WHERE dedup_fingerprint='fp-keep-pending'"
    ).fetchone()[0]
    version = conn.execute("SELECT version FROM schema_meta WHERE id = 1").fetchone()[0]
    conn.close()
    assert water == ("住", "住房")
    assert transfer == "内部转账/还款"
    assert pending == "待定"
    assert version >= 2


def test_transit_card_and_gaode_taxi_merchant_rules(client):
    from openpyxl import Workbook

    from app.categorize import normalize_merchant

    assert normalize_merchant("上海公共交通卡股份有限公司\u00a0 ") == "上海公共交通卡股份有限公司"

    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["交易时间", "交易类型", "交易对方", "商品", "收/支", "金额(元)", "支付方式", "当前状态", "交易单号", "商户单号", "备注"])
    sheet.append(["2026-12-05 08:00:00", "商户消费", "上海公共交通卡股份有限公司\u00a0", "乘车", "支出", "5.00", "零钱", "支付成功", "METRO1", "M1", "/"])
    sheet.append(["2026-12-05 08:10:00", "商户消费", "  高德打车  ", "行程", "支出", "22.00", "零钱", "支付成功", "GAODE1", "M2", "/"])
    sheet.append(["2026-12-05 08:20:00", "商户消费", "高德地图", "会员", "支出", "9.00", "零钱", "支付成功", "GAODE2", "M3", "/"])
    sheet.append(["2026-12-05 08:30:00", "商户消费", "某某公共交通有限公司", "票款", "支出", "3.00", "零钱", "支付成功", "BUS1", "M4", "/"])
    buffer = io.BytesIO()
    workbook.save(buffer)
    assert client.post("/api/import", files={"file": ("merchant-rules.xlsx", buffer.getvalue())}, data={"password": ""}).status_code == 200
    day = client.get("/api/days/2026-12-05").json()
    by_order = {item["order_id"]: item for item in day["transactions"]}
    assert (by_order["METRO1"]["category"], by_order["METRO1"]["subcategory"]) == ("行", "地铁")
    assert by_order["METRO1"]["category_origin"] == "confirmed"
    assert (by_order["GAODE1"]["category"], by_order["GAODE1"]["subcategory"]) == ("行", "打车")
    assert by_order["GAODE1"]["category_origin"] == "confirmed"
    assert by_order["GAODE2"]["subcategory"] != "打车"
    assert by_order["GAODE2"]["category_origin"] != "confirmed" or by_order["GAODE2"]["subcategory"] != "打车"
    assert (by_order["BUS1"]["category"], by_order["BUS1"]["subcategory"]) != ("行", "地铁")
    # They should remain in the category review queue when not auto-confirmed
    review = {item["order_id"]: item for item in client.get("/api/review?month=2026-12&queue=category").json()["items"]}
    assert "METRO1" not in review
    assert "GAODE1" not in review
    assert "GAODE2" in review
    assert "BUS1" in review


def test_merchant_rule_backfill_skips_other_confirmations(tmp_path):
    import sqlite3

    from app.db import init_db

    db = tmp_path / "backfill.sqlite"
    init_db(db)
    conn = sqlite3.connect(db)
    now = "2026-12-01T00:00:00Z"
    conn.execute(
        """
        INSERT INTO import_batches (
            platform, layout, filename, file_sha256, imported_at,
            parsed_count, inserted_count, duplicate_count
        ) VALUES ('wechat', 'excel', 'old.xlsx', 'abc', ?, 3, 3, 0)
        """,
        (now,),
    )
    batch_id = conn.execute("SELECT id FROM import_batches").fetchone()[0]
    conn.execute(
        """
        INSERT INTO transactions (
            platform, transacted_at, merchant, description, amount_cents, direction,
            suggested_category, suggested_subcategory, confirmed_category, confirmed_subcategory,
            import_batch_id, dedup_fingerprint, created_at, updated_at
        ) VALUES
            ('wechat', '2026-11-02 10:00:00', ?, '乘车', 500, 'out', NULL, NULL, NULL, NULL, ?, 'fp-m1', ?, ?),
            ('wechat', '2026-11-03 10:00:00', ' 高德打车', '行程', 2200, 'out', '住', '日用', NULL, NULL, ?, 'fp-m2', ?, ?),
            ('wechat', '2026-11-04 10:00:00', '高德打车', '行程', 1800, 'out', '食', '餐饮其他', '食', '餐饮其他', ?, 'fp-m3', ?, ?)
        """,
        ("上海公共交通卡股份有限公司\u00a0", batch_id, now, now, batch_id, now, now, batch_id, now, now),
    )
    conn.commit()
    conn.close()

    init_db(db)
    conn = sqlite3.connect(db)
    one = conn.execute(
        "SELECT suggested_category, suggested_subcategory, confirmed_category, confirmed_subcategory FROM transactions WHERE dedup_fingerprint='fp-m1'"
    ).fetchone()
    two = conn.execute(
        "SELECT suggested_category, suggested_subcategory, confirmed_category, confirmed_subcategory FROM transactions WHERE dedup_fingerprint='fp-m2'"
    ).fetchone()
    three = conn.execute(
        "SELECT suggested_category, suggested_subcategory, confirmed_category, confirmed_subcategory FROM transactions WHERE dedup_fingerprint='fp-m3'"
    ).fetchone()
    assert one == ("行", "地铁", "行", "地铁")
    assert two == ("行", "打车", "行", "打车")
    assert three == ("食", "餐饮其他", "食", "餐饮其他")
    conn.close()


def test_dining_meal_slots_platforms_and_apple(client):
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["交易时间", "交易类型", "交易对方", "商品", "收/支", "金额(元)", "支付方式", "当前状态", "交易单号", "商户单号", "备注"])
    rows = [
        ("2026-12-06 07:30:00", "商户消费", "北京寿司郎餐饮有限公司", "用餐", "支出", "88.00", "零钱", "支付成功", "DINER1", "M1", "/"),
        ("2026-12-06 12:10:00", "商户消费", "某某餐饮有限公司", "堂食", "支出", "40.00", "零钱", "支付成功", "DINER2", "M2", "/"),
        ("2026-12-06 18:40:00", "商户消费", "街边烧烤店", "烧烤拼盘", "支出", "66.00", "零钱", "支付成功", "DINER3", "M3", "/"),
        ("2026-12-06 19:00:00", "商户消费", "水果捞", "水果杯", "支出", "18.00", "零钱", "支付成功", "FRUIT2", "M4", "/"),
        ("2026-12-06 19:10:00", "商户消费", "便利店", "零食大礼包", "支出", "12.00", "零钱", "支付成功", "SNACK2", "M5", "/"),
        ("2026-12-06 12:20:00", "商户消费", "美团", "寿司郎·拼单", "支出", "50.00", "零钱", "支付成功", "MT1", "M6", "/"),
        ("2026-12-06 12:30:00", "商户消费", "淘宝闪购", "纸巾", "支出", "9.90", "零钱", "支付成功", "TB1", "M7", "/"),
        ("2026-12-06 13:00:00", "商户消费", "Apple Store", "配件", "支出", "99.00", "零钱", "支付成功", "AP1", "M8", "/"),
        ("2026-12-06 13:10:00", "商户消费", "果园直供", "苹果五斤", "支出", "25.00", "零钱", "支付成功", "AP2", "M9", "/"),
        ("2026-12-06 19:20:00", "商户消费", "豆浆铺", "豆浆", "支出", "3.00", "零钱", "支付成功", "DOU1", "M10", "/"),
        ("2026-12-06 08:00:00", "商户消费", "豆浆铺", "豆浆", "支出", "3.00", "零钱", "支付成功", "DOU2", "M11", "/"),
    ]
    for row in rows:
        sheet.append(list(row))
    buffer = io.BytesIO()
    workbook.save(buffer)
    assert client.post("/api/import", files={"file": ("dining.xlsx", buffer.getvalue())}, data={"password": ""}).status_code == 200
    day = client.get("/api/days/2026-12-06").json()
    by_order = {item["order_id"]: item for item in day["transactions"]}
    assert (by_order["DINER1"]["category"], by_order["DINER1"]["subcategory"]) == ("食", "早餐")
    assert (by_order["DINER2"]["category"], by_order["DINER2"]["subcategory"]) == ("食", "午餐")
    assert (by_order["DINER3"]["category"], by_order["DINER3"]["subcategory"]) == ("食", "晚餐")
    assert (by_order["FRUIT2"]["category"], by_order["FRUIT2"]["subcategory"]) == ("食", "水果")
    assert (by_order["SNACK2"]["category"], by_order["SNACK2"]["subcategory"]) == ("食", "零食")
    assert (by_order["MT1"]["category"], by_order["MT1"]["subcategory"]) == ("食", "午餐")
    assert (by_order["TB1"]["category"], by_order["TB1"]["subcategory"]) == ("食", "午餐")
    assert (by_order["AP1"]["category"], by_order["AP1"]["subcategory"]) == ("其他", "数码")
    assert by_order["AP2"]["subcategory"] != "数码"
    # 晚上的豆浆按付款时间归晚餐，而不是强行早餐
    assert (by_order["DOU1"]["category"], by_order["DOU1"]["subcategory"]) == ("食", "晚餐")
    assert (by_order["DOU2"]["category"], by_order["DOU2"]["subcategory"]) == ("食", "早餐")


def test_shutdown_endpoint_triggers_callback_once(tmp_path):
    import threading

    plain_app = create_app(tmp_path / "plain.sqlite")
    with TestClient(plain_app) as plain_client:
        assert plain_client.get("/api/health").json() == {"ok": True, "can_shutdown": False}
        assert plain_client.post("/api/shutdown").status_code == 400

    called = threading.Event()
    calls: list[int] = []

    def stop_server() -> None:
        calls.append(1)
        called.set()

    desktop_app = create_app(tmp_path / "desktop.sqlite", on_shutdown=stop_server)
    with TestClient(desktop_app) as desktop_client:
        assert desktop_client.get("/api/health").json() == {"ok": True, "can_shutdown": True}
        first = desktop_client.post("/api/shutdown")
        assert first.status_code == 200
        assert first.json()["ok"] is True
        assert called.wait(timeout=1.5)
        second = desktop_client.post("/api/shutdown")
        assert second.status_code == 200
        assert len(calls) == 1


def test_desktop_app_bundle_and_quit_button_present():
    import plistlib

    html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
    assert 'id="quit-btn"' in html
    assert 'id="closed-view"' in html
    assert "styles.css?v=39" in html
    assert "app.js?v=42" in html

    bundle = ROOT / "月末账单工作台.app"
    executable = bundle / "Contents" / "MacOS" / "WorkbenchLauncher"
    icon = bundle / "Contents" / "Resources" / "AppIcon.icns"
    plist_path = bundle / "Contents" / "Info.plist"
    assert executable.is_file()
    assert executable.stat().st_mode & 0o111
    assert icon.is_file() and icon.read_bytes()[:4] == b"icns"
    with plist_path.open("rb") as fh:
        info = plistlib.load(fh)
    assert "WorkbenchProjectRoot" not in info
    joined = " ".join(value for value in info.values() if isinstance(value, str))
    assert "/Users/" not in joined
    assert "/home/" not in joined

    swift = (ROOT / "scripts" / "macos_launcher.swift").read_text(encoding="utf-8")
    resolver = swift.split("func resolveProjectRoot", 1)[1].split("func startBackend", 1)[0]
    assert "bundleURL.deletingLastPathComponent()" in resolver
    assert "WorkbenchProjectRoot" not in resolver
    assert "fileURLWithPath" not in resolver
    assert "NSWindow" not in swift
    assert "setupControlWindow" not in swift

    import importlib.util

    spec = importlib.util.spec_from_file_location("build_mac_app", ROOT / "scripts" / "build_mac_app.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.launcher_project_root(bundle) == ROOT.resolve()
    assert "WorkbenchProjectRoot" not in (ROOT / "scripts" / "build_mac_app.py").read_text(encoding="utf-8")


def test_merchant_normalization_in_category_and_income_review(client):
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["交易时间", "交易类型", "交易对方", "商品", "收/支", "金额(元)", "支付方式", "当前状态", "交易单号", "商户单号", "备注"])
    sheet.append(["2026-12-03 10:00:00", "商户消费", "测试小店\u00a0", "笔记本", "支出", "12.00", "零钱", "支付成功", "N-OUT-1", "MO-1", "/"])
    sheet.append(["2026-12-04 10:00:00", "商户消费", " 测试小店 ", "笔芯", "支出", "5.00", "零钱", "支付成功", "N-OUT-2", "MO-2", "/"])
    sheet.append(["2026-12-03 11:00:00", "转账", "测试亲友\u00a0", "转账", "收入", "100.00", "零钱", "已存入零钱", "N-IN-1", "/", "/"])
    sheet.append(["2026-12-04 11:00:00", "转账", "测试亲友", "转账", "收入", "50.00", "零钱", "已存入零钱", "N-IN-2", "/", "/"])
    buf = io.BytesIO()
    workbook.save(buf)
    assert client.post("/api/import", files={"file": ("norm.xlsx", buf.getvalue())}, data={"password": ""}).status_code == 200

    cat_items = client.get("/api/review?month=2026-12&queue=category").json()["items"]
    first_out = next(item for item in cat_items if item["order_id"] == "N-OUT-1")
    assert client.post("/api/review/category", json={"tx_id": first_out["id"], "category": "其他", "subcategory": "学习"}).status_code == 200
    assert client.get("/api/review?month=2026-12&queue=category").json()["items"] == []

    side_items = client.get("/api/review?month=2026-12&queue=side").json()["items"]
    first_in = next(item for item in side_items if item["order_id"] == "N-IN-1")
    assert client.post("/api/review/income", json={"tx_id": first_in["id"], "bucket": "生活费", "whitelist": True}).status_code == 200
    assert client.get("/api/review?month=2026-12&queue=side").json()["items"] == []

    follow = Workbook()
    fs = follow.active
    fs.append(["交易时间", "交易类型", "交易对方", "商品", "收/支", "金额(元)", "支付方式", "当前状态", "交易单号", "商户单号", "备注"])
    fs.append(["2026-12-05 11:00:00", "转账", " 测试亲友\u00a0", "转账", "收入", "30.00", "零钱", "已存入零钱", "N-IN-3", "/", "/"])
    fbuf = io.BytesIO()
    follow.save(fbuf)
    assert client.post("/api/import", files={"file": ("norm2.xlsx", fbuf.getvalue())}, data={"password": ""}).status_code == 200
    day5 = client.get("/api/days/2026-12-05").json()["transactions"][0]
    assert day5["income_bucket"] == "生活费"
    assert day5["income_bucket_origin"] == "confirmed"


def test_multiple_partial_refunds_accumulate_and_dismiss_unmatched(client):
    wb1 = Workbook()
    s1 = wb1.active
    s1.append(["交易时间", "交易类型", "交易对方", "商品", "收/支", "金额(元)", "支付方式", "当前状态", "交易单号", "商户单号", "备注"])
    s1.append(["2026-12-01 10:00:00", "商户消费", "合并商店", "两件商品", "支出", "100.00", "零钱", "支付成功", "M-ORIG", "M-MERCH", "/"])
    s1.append(["2026-12-02 10:00:00", "退款", "合并商店", "退款", "收入", "30.00", "零钱", "已全额退款", "M-REF-1", "M-MERCH", "/"])
    s1.append(["2026-12-03 10:00:00", "退款", "独立商户", "退款", "收入", "15.00", "零钱", "已存入零钱", "U-REF-1", "U-MERCH", "/"])
    b1 = io.BytesIO()
    wb1.save(b1)
    assert client.post("/api/import", files={"file": ("multi1.xlsx", b1.getvalue())}, data={"password": ""}).status_code == 200

    cases = client.get("/api/review?month=2026-12&queue=refund").json()["items"]
    pair1 = next(item for item in cases if item["kind"] == "pair")
    assert client.post("/api/review/refund", json={"link_id": pair1["id"], "action": "partial", "amount": "30.00"}).status_code == 200
    assert client.get("/api/summary?month=2026-12").json()["spending_cents"] == 7000

    unmatched = next(item for item in cases if item["kind"] == "unmatched")
    dismissed = client.post("/api/review/refund", json={"action": "dismiss_unmatched", "tx_id": unmatched["refund"]["id"]})
    assert dismissed.status_code == 200
    assert client.get("/api/review?month=2026-12&queue=refund").json()["items"] == []
    side_ids = {item["id"] for item in client.get("/api/review?month=2026-12&queue=side").json()["items"]}
    assert unmatched["refund"]["id"] in side_ids

    wb2 = Workbook()
    s2 = wb2.active
    s2.append(["交易时间", "交易类型", "交易对方", "商品", "收/支", "金额(元)", "支付方式", "当前状态", "交易单号", "商户单号", "备注"])
    s2.append(["2026-12-04 10:00:00", "退款", "合并商店", "第二次退款", "收入", "70.00", "零钱", "已全额退款", "M-REF-2", "M-MERCH", "/"])
    b2 = io.BytesIO()
    wb2.save(b2)
    assert client.post("/api/import", files={"file": ("multi2.xlsx", b2.getvalue())}, data={"password": ""}).status_code == 200

    cases2 = client.get("/api/review?month=2026-12&queue=refund").json()["items"]
    pair2 = next(item for item in cases2 if item["kind"] == "pair")
    assert pair2["original"]["amount_cents"] == 10000
    assert pair2["original"]["refund_offset_cents"] == 3000
    assert pair2["original"]["remaining_cents"] == 7000
    assert pair2["refund"]["amount_cents"] == 7000
    assert pair2["refund"]["amount_cents"] >= pair2["original"]["remaining_cents"]
    assert client.post("/api/review/refund", json={"link_id": pair2["id"], "action": "confirm_full"}).status_code == 200
    assert client.get("/api/summary?month=2026-12").json()["spending_cents"] == 0
    day1 = client.get("/api/days/2026-12-01").json()["transactions"][0]
    assert day1["folded"] is True


def test_markdown_export_escapes_pipes_and_newlines(client):
    wb = Workbook()
    s = wb.active
    s.append(["交易时间", "交易类型", "交易对方", "商品", "收/支", "金额(元)", "支付方式", "当前状态", "交易单号", "商户单号", "备注"])
    s.append(["2026-12-09 15:00:00", "转账", "甲方|公司", "设计稿\n二期", "收入", "500.00", "零钱", "已存入零钱", "MD-IN-1", "/", "/"])
    buf = io.BytesIO()
    wb.save(buf)
    assert client.post("/api/import", files={"file": ("md.xlsx", buf.getvalue())}, data={"password": ""}).status_code == 200
    side = client.get("/api/review?month=2026-12&queue=side").json()["items"]
    assert client.post("/api/review/income", json={"tx_id": side[0]["id"], "bucket": "外快", "whitelist": False}).status_code == 200
    md = client.get("/api/export/markdown?month=2026-12").content.decode("utf-8")
    assert "| 2026-12-09 | 甲方\\|公司 | 设计稿 二期 | 500.00 |" in md



def test_new_subcategories_custom_other_and_platform_food_suggestions(client):
    from openpyxl import Workbook

    from app.constants import SUBCATEGORY_CHOICES, is_allowed_subcategory

    choices = list(SUBCATEGORY_CHOICES)
    assert ("话费", "其他") in choices
    assert ("转账", "其他") in choices
    assert ("咖啡/奶茶", "食") in choices
    for major in ("衣", "食", "住", "行", "其他"):
        assert ("其他", major) in choices
    assert is_allowed_subcategory("衣", "宠物")
    assert is_allowed_subcategory("衣", "其他")
    assert not is_allowed_subcategory("衣", "火车")
    assert not is_allowed_subcategory("食", "交通")

    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["交易时间", "交易类型", "交易对方", "商品", "收/支", "金额(元)", "支付方式", "当前状态", "交易单号", "商户单号", "备注"])
    rows = [
        ("2026-12-08 12:15:00", "商户消费", "淘宝闪购", "纸巾", "支出", "9.90", "零钱", "支付成功", "TB-FOOD", "T1", "/"),
        ("2026-12-08 18:30:00", "商户消费", "美团", "外卖", "支出", "28.00", "零钱", "支付成功", "MT-FOOD", "T2", "/"),
        ("2026-12-08 12:40:00", "商户消费", "饿了么", "纸巾", "支出", "6.00", "零钱", "支付成功", "ELM-1", "T3", "/"),
        ("2026-12-08 09:00:00", "商户消费", "中铁网络", "火车票", "支出", "120.00", "零钱", "支付成功", "RAIL-1", "T4", "/"),
        ("2026-12-08 15:00:00", "商户消费", "瑞幸咖啡", "生椰拿铁", "支出", "15.00", "零钱", "支付成功", "COF-1", "T5", "/"),
        ("2026-12-08 16:00:00", "商户消费", "宠物店", "猫粮", "支出", "45.00", "零钱", "支付成功", "PET-1", "T6", "/"),
    ]
    for row in rows:
        sheet.append(list(row))
    buffer = io.BytesIO()
    workbook.save(buffer)
    assert client.post("/api/import", files={"file": ("cats.xlsx", buffer.getvalue())}, data={"password": ""}).status_code == 200

    day = client.get("/api/days/2026-12-08").json()
    by_order = {item["order_id"]: item for item in day["transactions"]}
    assert (by_order["TB-FOOD"]["category"], by_order["TB-FOOD"]["subcategory"]) == ("食", "午餐")
    assert by_order["TB-FOOD"]["category_origin"] == "suggested"
    assert (by_order["MT-FOOD"]["category"], by_order["MT-FOOD"]["subcategory"]) == ("食", "晚餐")
    assert by_order["MT-FOOD"]["category_origin"] == "suggested"
    assert by_order["ELM-1"]["category"] != "食"
    assert (by_order["RAIL-1"]["category"], by_order["RAIL-1"]["subcategory"]) == ("行", "火车")
    assert (by_order["COF-1"]["category"], by_order["COF-1"]["subcategory"]) == ("食", "咖啡/奶茶")

    review = client.get("/api/review?month=2026-12&queue=category").json()
    options = {(item["name"], item["major"]) for item in review["subcategories"]}
    assert ("话费", "其他") in options
    assert ("转账", "其他") in options
    assert ("咖啡/奶茶", "食") in options
    assert ("其他", "衣") in options

    pet = by_order["PET-1"]
    saved = client.post(
        "/api/review/category",
        json={"tx_id": pet["id"], "category": "住", "subcategory": "宠物"},
    )
    assert saved.status_code == 200
    day = client.get("/api/days/2026-12-08").json()
    by_order = {item["order_id"]: item for item in day["transactions"]}
    assert (by_order["PET-1"]["category"], by_order["PET-1"]["subcategory"]) == ("住", "宠物")
    assert by_order["PET-1"]["category_origin"] == "confirmed"

    summary = client.get("/api/summary?month=2026-12").json()
    house = next(item for item in summary["categories"] if item["key"] == "住")
    assert any(sub["key"] == "宠物" and sub["cents"] == 4500 for sub in house["subs"])

    review = client.get("/api/review?month=2026-12&queue=category").json()
    options = {(item["name"], item["major"]) for item in review["subcategories"]}
    assert ("宠物", "住") in options

    rejected = client.post(
        "/api/review/category",
        json={"tx_id": pet["id"], "category": "衣", "subcategory": "火车"},
    )
    assert rejected.status_code == 400


def test_china_mobile_is_confirmed_as_phone_bill(client):
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["交易时间", "交易类型", "交易对方", "商品", "收/支", "金额(元)", "支付方式", "当前状态", "交易单号", "商户单号", "备注"])
    sheet.append(["2026-12-06 09:00:00", "商户消费", "中国移动", "话费充值", "支出", "30.00", "零钱", "支付成功", "CM-1", "M1", "/"])
    sheet.append(["2026-12-06 09:10:00", "商户消费", "支付宝", "中国移动通信集团话费", "支出", "50.00", "零钱", "支付成功", "CM-2", "M2", "/"])
    sheet.append(["2026-12-06 09:20:00", "商户消费", "中国移动网上营业厅", "充值", "支出", "20.00", "零钱", "支付成功", "CM-3", "M3", "/"])
    buffer = io.BytesIO()
    workbook.save(buffer)
    assert client.post("/api/import", files={"file": ("mobile.xlsx", buffer.getvalue())}, data={"password": ""}).status_code == 200
    day = client.get("/api/days/2026-12-06").json()
    by_order = {item["order_id"]: item for item in day["transactions"]}
    for order_id in ("CM-1", "CM-2", "CM-3"):
        assert (by_order[order_id]["category"], by_order[order_id]["subcategory"]) == ("其他", "话费")
        assert by_order[order_id]["category_origin"] == "confirmed"
    review = {item["order_id"]: item for item in client.get("/api/review?month=2026-12&queue=category").json()["items"]}
    assert "CM-1" not in review
    assert "CM-2" not in review
    assert "CM-3" not in review


def test_china_mobile_backfill_confirms_existing_and_keeps_other_confirmations(tmp_path):
    import sqlite3

    from app.db import init_db

    db = tmp_path / "mobile.sqlite"
    init_db(db)
    conn = sqlite3.connect(db)
    now = "2026-12-01T00:00:00Z"
    conn.execute(
        """
        INSERT INTO import_batches (
            platform, layout, filename, file_sha256, imported_at,
            parsed_count, inserted_count, duplicate_count
        ) VALUES ('wechat', 'excel', 'old.xlsx', 'mobile', ?, 2, 2, 0)
        """,
        (now,),
    )
    batch_id = conn.execute("SELECT id FROM import_batches").fetchone()[0]
    conn.execute(
        """
        INSERT INTO transactions (
            platform, transacted_at, merchant, description, amount_cents, direction,
            suggested_category, suggested_subcategory, confirmed_category, confirmed_subcategory,
            import_batch_id, dedup_fingerprint, created_at, updated_at
        ) VALUES
            ('alipay', '2026-11-08 10:00:00', '支付宝', '中国移动话费', 3000, 'out', NULL, NULL, NULL, NULL, ?, 'fp-cm1', ?, ?),
            ('wechat', '2026-11-09 10:00:00', '中国移动', '充值', 2000, 'out', '住', '日用', '住', '日用', ?, 'fp-cm2', ?, ?)
        """,
        (batch_id, now, now, batch_id, now, now),
    )
    conn.commit()
    conn.close()

    init_db(db)
    conn = sqlite3.connect(db)
    one = conn.execute(
        "SELECT suggested_category, suggested_subcategory, confirmed_category, confirmed_subcategory FROM transactions WHERE dedup_fingerprint='fp-cm1'"
    ).fetchone()
    two = conn.execute(
        "SELECT suggested_category, suggested_subcategory, confirmed_category, confirmed_subcategory FROM transactions WHERE dedup_fingerprint='fp-cm2'"
    ).fetchone()
    assert one == ("其他", "话费", "其他", "话费")
    assert two == ("住", "日用", "住", "日用")
    conn.close()


def test_subcategory_orders_match_chart_slice(client):
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["交易时间", "交易类型", "交易对方", "商品", "收/支", "金额(元)", "支付方式", "当前状态", "交易单号", "商户单号", "备注"])
    sheet.append(["2026-12-02 12:10:00", "商户消费", "星巴克", "咖啡", "支出", "22.00", "零钱", "支付成功", "SB-1", "S1", "/"])
    sheet.append(["2026-12-03 18:10:00", "商户消费", "某餐厅", "晚餐", "支出", "40.00", "零钱", "支付成功", "DN-1", "S2", "/"])
    buffer = io.BytesIO()
    workbook.save(buffer)
    assert client.post("/api/import", files={"file": ("orders.xlsx", buffer.getvalue())}, data={"password": ""}).status_code == 200

    day = client.get("/api/days/2026-12-02").json()
    coffee = next(item for item in day["transactions"] if item["order_id"] == "SB-1")
    saved = client.post(
        "/api/review/category",
        json={"tx_id": coffee["id"], "category": "食", "subcategory": "咖啡/奶茶"},
    )
    assert saved.status_code == 200

    orders = client.get("/api/category-orders", params={"month": "2026-12", "category": "食", "subcategory": "咖啡/奶茶"}).json()
    assert orders["count"] == 1
    assert orders["spending_cents"] == 2200
    assert orders["transactions"][0]["order_id"] == "SB-1"

    summary = client.get("/api/summary?month=2026-12").json()
    food = next(item for item in summary["categories"] if item["key"] == "食")
    chart = next(sub["cents"] for sub in food["subs"] if sub["key"] == "咖啡/奶茶")
    assert chart == orders["spending_cents"]

    page = client.get("/orders")
    assert page.status_code == 200
    assert 'id="orders-back"' in page.text
    review_page = client.get("/review")
    assert 'id="review-back"' in review_page.text
    assert 'id="month-dialog"' in review_page.text
    assert 'type="month"' not in review_page.text


def test_transactions_filter_date_bounds_and_direction(client):
    _upload(client, WECHAT)
    _upload(client, ALIPAY)
    summary_before = client.get("/api/summary?month=2026-12").json()

    # 1. 本月 + 收入: only income rows, subtotal == sum of listed amounts, neutral excluded
    in_resp = client.get("/api/transactions", params={"start": "2026-12-01", "end": "2026-12-31", "direction": "in"})
    assert in_resp.status_code == 200
    in_body = in_resp.json()
    assert in_body["count"] > 0
    assert all(item["direction"] == "in" for item in in_body["transactions"])
    assert in_body["in_cents"] == sum(item["amount_cents"] for item in in_body["transactions"])
    assert in_body["total_cents"] == in_body["in_cents"]
    assert in_body["out_cents"] == 0
    # 上方当月总览不变
    assert client.get("/api/summary?month=2026-12").json()["spending_cents"] == summary_before["spending_cents"]

    # 2. 跨月自定义 + 支出: inclusive start/end days
    _upload(client, FIXTURES / "alipay_classic_2026-11_demo.csv")
    cross_resp = client.get(
        "/api/transactions",
        params={"start": "2026-11-01", "end": "2026-12-01", "direction": "out"},
    )
    assert cross_resp.status_code == 200
    cross_body = cross_resp.json()
    assert cross_body["count"] > 0
    assert all(item["direction"] == "out" for item in cross_body["transactions"])
    assert cross_body["out_cents"] == sum(item["amount_cents"] for item in cross_body["transactions"])
    dates = {item["transacted_at"][:10] for item in cross_body["transactions"]}
    assert "2026-12-01" in dates
    assert all("2026-11-01" <= d <= "2026-12-01" for d in dates)

    # 3. 切回「全部」: includes both in and out, excludes neutral
    all_resp = client.get("/api/transactions", params={"start": "2026-12-01", "end": "2026-12-31", "direction": "all"})
    assert all_resp.status_code == 200
    all_body = all_resp.json()
    assert all(item["direction"] in {"in", "out"} for item in all_body["transactions"])
    assert all_body["in_cents"] == in_body["in_cents"]
    assert all_body["out_cents"] == sum(
        item["amount_cents"] for item in all_body["transactions"] if item["direction"] == "out"
    )
    assert all_body["count"] == len(all_body["transactions"])

    # 4. 空区间: HTTP 200, empty list
    empty_resp = client.get("/api/transactions", params={"start": "2025-01-01", "end": "2025-01-31", "direction": "all"})
    assert empty_resp.status_code == 200
    empty_body = empty_resp.json()
    assert empty_body["count"] == 0
    assert empty_body["in_cents"] == 0
    assert empty_body["out_cents"] == 0
    assert empty_body["transactions"] == []

    # 5. 起止日期反了 / 非法类型: HTTP 400
    bad_range = client.get("/api/transactions", params={"start": "2026-12-10", "end": "2026-12-01", "direction": "all"})
    assert bad_range.status_code == 400
    bad_dir = client.get("/api/transactions", params={"start": "2026-12-01", "end": "2026-12-10", "direction": "weird"})
    assert bad_dir.status_code == 400
