"""Income category summary and income category filter, using fictional fixtures only."""

from pathlib import Path

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
WECHAT = FIXTURES / "wechat_2026-12_demo.xlsx"
ALIPAY = FIXTURES / "alipay_2026-12_demo.csv"

BUCKETS = ["待定", "人情往来", "退款或AA冲减", "外快", "生活费", "余额宝收入", "内部转账/还款", "其他"]
DEC = {"start": "2026-12-01", "end": "2026-12-31"}


def _upload(client, path: Path):
    response = client.post("/api/import", files={"file": (path.name, path.read_bytes())})
    assert response.status_code == 200


def _income(client, bucket: str = ""):
    params = dict(DEC, direction="in")
    if bucket:
        params["income_bucket"] = bucket
    response = client.get("/api/transactions", params=params)
    assert response.status_code == 200
    return response.json()


def _by_key(body):
    return {item["key"]: item for item in body["income_categories"]}


def _confirm(client, tx_id: int, bucket: str):
    response = client.post("/api/review/income", json={"tx_id": tx_id, "bucket": bucket})
    assert response.status_code == 200


def test_income_category_summary_adds_up_to_income_total(client):
    _upload(client, WECHAT)
    _upload(client, ALIPAY)
    body = _income(client)
    assert [item["key"] for item in body["income_categories"]] == BUCKETS
    assert body["income_total_cents"] == body["in_cents"]
    assert sum(item["cents"] for item in body["income_categories"]) == body["in_cents"]
    assert sum(item["count"] for item in body["income_categories"]) == body["count"]
    # Nothing confirmed yet: suggestions are not treated as confirmed, all income is 待定.
    assert any(item["income_bucket_origin"] == "suggested" for item in body["transactions"])
    assert _by_key(body)["待定"]["cents"] == body["in_cents"]
    assert all(item["income_category"] == "待定" for item in body["transactions"])

    rows = body["transactions"]
    plain = [item for item in rows if not item["refund_candidate"]]
    _confirm(client, plain[0]["id"], "外快")
    _confirm(client, plain[1]["id"], "生活费")
    _confirm(client, plain[2]["id"], "内部转账/还款")
    refund_row = next(item for item in rows if item["refund_candidate"])
    _confirm(client, refund_row["id"], "退款或AA冲减")

    body = _income(client)
    cats = _by_key(body)
    assert cats["外快"]["cents"] == plain[0]["amount_cents"]
    assert cats["生活费"]["cents"] == plain[1]["amount_cents"]
    assert cats["内部转账/还款"]["cents"] == plain[2]["amount_cents"]
    assert cats["退款或AA冲减"]["cents"] == refund_row["amount_cents"]
    assert sum(item["cents"] for item in body["income_categories"]) == body["in_cents"] == body["income_total_cents"]


def test_income_category_filter_lists_only_that_category(client):
    _upload(client, WECHAT)
    _upload(client, ALIPAY)
    rows = _income(client)["transactions"]
    plain = [item for item in rows if not item["refund_candidate"]]
    _confirm(client, plain[0]["id"], "外快")
    _confirm(client, plain[1]["id"], "外快")

    full = _income(client)
    body = _income(client, "外快")
    assert body["count"] == 2
    assert {item["id"] for item in body["transactions"]} == {plain[0]["id"], plain[1]["id"]}
    assert all(item["income_category"] == "外快" for item in body["transactions"])
    assert body["in_cents"] == sum(item["amount_cents"] for item in body["transactions"])
    assert body["in_cents"] == plain[0]["amount_cents"] + plain[1]["amount_cents"]
    # The summary keeps showing every category for the range.
    assert body["income_categories"] == full["income_categories"]
    assert body["income_total_cents"] == full["in_cents"]

    pending = _income(client, "待定")
    assert all(item["income_category"] == "待定" for item in pending["transactions"])
    assert pending["count"] == full["count"] - 2
    assert pending["in_cents"] == sum(item["amount_cents"] for item in pending["transactions"])

    empty = _income(client, "人情往来")
    assert empty["count"] == 0 and empty["in_cents"] == 0 and empty["transactions"] == []


def test_changing_income_category_updates_summary_and_filter(client):
    _upload(client, WECHAT)
    _upload(client, ALIPAY)
    plain = [item for item in _income(client)["transactions"] if not item["refund_candidate"]]
    target = plain[0]
    _confirm(client, target["id"], "外快")
    assert _by_key(_income(client))["外快"]["cents"] == target["amount_cents"]

    # Existing backend endpoint, standing in for a change-category entry that is not built.
    _confirm(client, target["id"], "人情往来")
    body = _income(client)
    cats = _by_key(body)
    assert cats["外快"]["cents"] == 0
    assert cats["人情往来"]["cents"] == target["amount_cents"]
    assert sum(item["cents"] for item in body["income_categories"]) == body["in_cents"]
    assert _income(client, "外快")["count"] == 0
    moved = _income(client, "人情往来")
    assert [item["id"] for item in moved["transactions"]] == [target["id"]]
    assert moved["in_cents"] == target["amount_cents"]


def test_income_bucket_param_does_not_change_other_directions(client):
    _upload(client, WECHAT)
    _upload(client, ALIPAY)
    for direction in ("all", "out"):
        base = client.get("/api/transactions", params=dict(DEC, direction=direction)).json()
        with_bucket = client.get(
            "/api/transactions", params=dict(DEC, direction=direction, income_bucket="外快")
        ).json()
        assert with_bucket == base
        assert "income_categories" not in base
    bad = client.get("/api/transactions", params=dict(DEC, direction="in", income_bucket="不存在"))
    assert bad.status_code == 400
    page = client.get("/").text
    assert 'id="income-category-panel"' in page


def test_income_summary_cards_are_the_filters(client):
    page = client.get("/").text
    script = client.get("/static/app.js").text
    assert 'id="income-bucket-filter"' not in page
    assert "income-merged" in page
    assert "全部收入分类" in script
    assert "state.filter.incomeBucket === bucket ? \"\" : bucket" not in script
    assert "function rowIncomeEditor" in script


def test_confirmed_offset_refunds_excluded_from_income_totals_and_keep_amounts(tmp_path):
    """Full and partial confirmed-offset refunds keep raw amounts and stay out of income totals."""
    import sqlite3
    from fastapi.testclient import TestClient
    from app.main import create_app

    app = create_app(tmp_path / "refund_display.sqlite")
    with TestClient(app) as client:
        _upload(client, WECHAT)
        conn = sqlite3.connect(app.state.db_path)
        batch_id = conn.execute("SELECT id FROM import_batches LIMIT 1").fetchone()[0]
        now = "2026-12-05T00:00:00Z"

        def insert_tx(ts, merchant, desc, amount, direction, status="支付成功", offset=0, match_status="none", fp=""):
            cur = conn.execute(
                """
                INSERT INTO transactions (
                    platform, transacted_at, merchant, description, amount_cents, direction,
                    status, refund_offset_cents, refund_match_status,
                    import_batch_id, dedup_fingerprint, created_at, updated_at
                ) VALUES ('alipay', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (ts, merchant, desc, amount, direction, status, offset, match_status, batch_id, fp, now, now),
            )
            return cur.lastrowid

        # Partial refund case: 204.00 expense with 191.00 + 9.00 = 200.00 refunded (use empty day 2026-12-28)
        exp_part = insert_tx("2026-12-28 08:00:00", "中铁网络", "火车票", 20400, "out", offset=20000, match_status="partial", fp="fp-exp-part")
        ref_191 = insert_tx("2026-12-28 09:00:00", "中铁网络", "退票款", 19100, "in", match_status="partial", fp="fp-ref-191")
        ref_9 = insert_tx("2026-12-28 09:05:00", "中铁网络", "差额退回", 900, "in", match_status="partial", fp="fp-ref-9")
        # Full refund case: 50.00 expense fully refunded by 50.00
        exp_full = insert_tx("2026-12-28 10:00:00", "某书店", "图书", 5000, "out", offset=5000, match_status="confirmed", fp="fp-exp-full")
        ref_50 = insert_tx("2026-12-28 11:00:00", "某书店", "退款", 5000, "in", match_status="confirmed", fp="fp-ref-50")
        # Normal income on same day
        norm_in = insert_tx("2026-12-28 12:00:00", "朋友", "转账", 3000, "in", fp="fp-norm-in")
        conn.commit()
        conn.close()

        # Day summary uses net spending: (204 - 200) + (50 - 50) = 4.00
        day_sum = client.get("/api/days/2026-12-28").json()
        assert day_sum["spending_cents"] == 400

        # Day transactions keep original amounts and refund offset metadata
        day_all = client.get("/api/transactions", params={"start": "2026-12-28", "end": "2026-12-28", "direction": "all"}).json()
        by_id = {tx["id"]: tx for tx in day_all["transactions"]}
        assert by_id[exp_part]["amount_cents"] == 20400
        assert by_id[exp_part]["refund_offset_cents"] == 20000
        assert by_id[exp_part]["refund_status"] == "partial"
        assert by_id[ref_191]["amount_cents"] == 19100 and by_id[ref_191]["refund_status"] == "partial"
        assert by_id[ref_9]["amount_cents"] == 900 and by_id[ref_9]["refund_status"] == "partial"
        assert by_id[exp_full]["amount_cents"] == 5000
        assert by_id[exp_full]["refund_offset_cents"] == 5000
        assert by_id[exp_full]["refund_status"] == "confirmed"
        assert by_id[ref_50]["amount_cents"] == 5000 and by_id[ref_50]["refund_status"] == "confirmed"
        # direction=all in_cents excludes confirmed/partial offset refunds
        assert day_all["in_cents"] == 3000

        # Income summary & in_cents exclude the 191 + 9 + 50 confirmed-offset refunds
        day_in = client.get("/api/transactions", params={"start": "2026-12-28", "end": "2026-12-28", "direction": "in"}).json()
        assert day_in["income_total_cents"] == day_in["in_cents"] == 3000
        assert sum(item["cents"] for item in day_in["income_categories"]) == 3000
        assert norm_in in {tx["id"] for tx in day_in["transactions"]}
        # Refund rows are still returned in the list so the UI can display them with 退款 / 已冲减
        assert {ref_191, ref_9, ref_50}.issubset({tx["id"] for tx in day_in["transactions"]})


def test_income_other_migration_from_seven_bucket_schema(tmp_path):
    import sqlite3

    from app.constants import INCOME_BUCKETS
    from app.db import SCHEMA_PATH, init_db

    db = tmp_path / "seven_buckets.sqlite"
    old_in = "IN ('待定', '人情往来', '退款或AA冲减', '外快', '生活费', '余额宝收入', '内部转账/还款')"
    new_in = "IN (" + ", ".join(f"'{bucket}'" for bucket in INCOME_BUCKETS) + ")"
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    assert schema.count(new_in) == 3
    legacy = schema.replace(new_in, old_in)

    conn = sqlite3.connect(db)
    conn.executescript(legacy)
    now = "2026-12-01T00:00:00Z"
    conn.execute("UPDATE schema_meta SET version = 2 WHERE id = 1")
    conn.execute(
        """
        INSERT INTO import_batches (
            platform, layout, filename, file_sha256, imported_at,
            parsed_count, inserted_count, duplicate_count
        ) VALUES ('wechat', 'excel', 'old.xlsx', 'sha-other', ?, 1, 1, 0)
        """,
        (now,),
    )
    batch_id = conn.execute("SELECT id FROM import_batches").fetchone()[0]
    conn.execute(
        """
        INSERT INTO transactions (
            platform, transacted_at, merchant, description, amount_cents, direction,
            suggested_income_bucket, confirmed_income_bucket,
            import_batch_id, dedup_fingerprint, created_at, updated_at
        ) VALUES ('wechat', '2026-12-05 10:00:00', '某平台', '返现', 1200, 'in', '待定', '外快', ?, 'fp-keep', ?, ?)
        """,
        (batch_id, now, now),
    )
    conn.commit()
    conn.close()

    init_db(db)

    conn = sqlite3.connect(db)
    # Existing confirmed row stays untouched
    kept = conn.execute("SELECT confirmed_income_bucket FROM transactions WHERE dedup_fingerprint='fp-keep'").fetchone()[0]
    assert kept == "外快"
    # Widened CHECK now allows '其他' on both transactions and counterparty_whitelist
    conn.execute(
        """
        INSERT INTO transactions (
            platform, transacted_at, merchant, description, amount_cents, direction,
            suggested_income_bucket, confirmed_income_bucket,
            import_batch_id, dedup_fingerprint, created_at, updated_at
        ) VALUES ('wechat', '2026-12-06 10:00:00', '杂项来源', '其他入账', 800, 'in', '待定', '其他', ?, 'fp-other', ?, ?)
        """,
        (batch_id, now, now),
    )
    conn.execute(
        """
        INSERT INTO counterparty_whitelist (counterparty, platform, income_bucket, note, created_at)
        VALUES ('杂项来源', 'wechat', '其他', '', ?)
        """,
        (now,),
    )
    conn.commit()
    conn.close()


def test_income_other_bucket_confirm_summary_and_filter(client):
    _upload(client, WECHAT)
    _upload(client, ALIPAY)
    rows = _income(client)["transactions"]
    plain = [item for item in rows if not item["refund_candidate"]]
    _confirm(client, plain[0]["id"], "其他")

    full = _income(client)
    cats = _by_key(full)
    assert cats["其他"]["cents"] == plain[0]["amount_cents"]
    assert cats["其他"]["count"] == 1
    assert sum(item["cents"] for item in full["income_categories"]) == full["in_cents"]

    filtered = _income(client, "其他")
    assert filtered["count"] == 1
    assert filtered["transactions"][0]["id"] == plain[0]["id"]
    assert filtered["transactions"][0]["income_category"] == "其他"
    assert filtered["in_cents"] == plain[0]["amount_cents"]
    assert filtered["income_categories"] == full["income_categories"]


def test_income_other_with_custom_note_and_exports(client):
    import io
    from openpyxl import load_workbook

    _upload(client, WECHAT)
    _upload(client, ALIPAY)
    rows = _income(client)["transactions"]
    plain = [item for item in rows if not item["refund_candidate"]]
    target = plain[0]
    side_tx = plain[1]

    # Over-length user_note is rejected
    too_long = client.post(
        "/api/review/income",
        json={"tx_id": target["id"], "bucket": "其他", "whitelist": False, "user_note": "x" * 501},
    )
    assert too_long.status_code == 400

    # Confirm income as 其他 with custom note/name
    resp = client.post(
        "/api/review/income",
        json={"tx_id": target["id"], "bucket": "其他", "whitelist": False, "user_note": "  闲鱼出二手耳机  "},
    )
    assert resp.status_code == 200

    # Echoes in filtered transactions & day dialog
    filtered = _income(client, "其他")
    assert filtered["count"] == 1
    assert filtered["transactions"][0]["user_note"] == "闲鱼出二手耳机"
    day_key = target["transacted_at"][:10]
    day_rows = client.get(f"/api/days/{day_key}").json()["transactions"]
    assert next(r for r in day_rows if r["id"] == target["id"])["user_note"] == "闲鱼出二手耳机"

    # Appears in range Markdown and Excel exports
    range_md = client.get("/api/export/range/markdown", params=dict(DEC, direction="in", income_bucket="其他")).text
    assert "闲鱼出二手耳机" in range_md
    range_xlsx = client.get("/api/export/range/excel", params=dict(DEC, direction="in", income_bucket="其他")).content
    wb_range = load_workbook(io.BytesIO(range_xlsx))
    detail_rows = list(wb_range["明细"].iter_rows(values_only=True))
    assert detail_rows[0][-1] == "备注"
    assert any(r[-1] == "闲鱼出二手耳机" for r in detail_rows[1:])

    # Monthly summary & monthly exports also include user_note for 外快
    resp_side = client.post(
        "/api/review/income",
        json={"tx_id": side_tx["id"], "bucket": "外快", "whitelist": False, "user_note": "周末摄影外拍"},
    )
    assert resp_side.status_code == 200
    summary = client.get("/api/summary?month=2026-12").json()
    assert next(r for r in summary["side_income"] if r["id"] == side_tx["id"])["user_note"] == "周末摄影外拍"
    month_md = client.get("/api/export/markdown?month=2026-12").text
    assert "周末摄影外拍" in month_md
    month_xlsx = client.get("/api/export/excel?month=2026-12").content
    wb_month = load_workbook(io.BytesIO(month_xlsx))
    side_rows = list(wb_month["外快"].iter_rows(values_only=True))
    assert side_rows[0][-1] == "备注"
    assert any(r[-1] == "周末摄影外拍" for r in side_rows[1:])

    # Frontend hooks present in both rowIncomeEditor and incomeCard
    js = (Path(__file__).resolve().parents[1] / "app" / "static" / "app.js").read_text(encoding="utf-8")
    row_editor = js.split("function rowIncomeEditor(", 1)[1].split("function rowExpenseEditor(", 1)[0]
    inc_card = js.split("function incomeCard(", 1)[1].split("function fineNote(", 1)[0]
    assert "填写其他收入名称/备注（可选）" in row_editor
    assert "user_note: otherNote.value" in row_editor
    assert "填写其他收入名称/备注（可选）" in inc_card
    assert "user_note: otherNote.value" in inc_card
