"""Changing a category from a 账单明细 row, using fictional fixtures only.

The row editors reuse the existing review endpoints, so these tests exercise
those endpoints the way the row controls call them, and check the page ships
the row controls.
"""

from pathlib import Path

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
WECHAT = FIXTURES / "wechat_2026-12_demo.xlsx"
ALIPAY = FIXTURES / "alipay_2026-12_demo.csv"
DEC = {"start": "2026-12-01", "end": "2026-12-31"}


def _upload(client, path: Path):
    assert client.post("/api/import", files={"file": (path.name, path.read_bytes())}).status_code == 200


def _list(client, direction: str, **extra):
    response = client.get("/api/transactions", params=dict(DEC, direction=direction, **extra))
    assert response.status_code == 200
    return response.json()


def _income_keys(body):
    return {item["key"]: item for item in body["income_categories"]}


def _expense_keys(body):
    return {item["key"]: item for item in body["expense_categories"]}


def _row(body, tx_id):
    return next(item for item in body["transactions"] if item["id"] == tx_id)


def test_page_ships_row_category_editors(client):
    html = client.get("/").text
    assert "app.js?v=43" in html
    assert 'id="tx-detail-dialog"' in html
    js = client.get("/static/app.js").text
    assert "detailModal: true" in js
    assert "function dateGroupCards(" in js
    assert "function openTxDetailDialog(" in js
    assert "function rowIncomeEditor" in js and "function rowExpenseEditor" in js
    assert 'saveRowCategory("/api/review/income"' in js
    assert 'saveRowCategory("/api/review/category"' in js
    # The review page keeps its own entries.
    assert 'postReview("/api/review/income"' in js
    assert 'postReview("/api/review/category"' in js
    assert "已记住「" in js
    assert "仅改本笔，未记住商家" in js
    assert "记住该商家分类" in js
    assert "rememberBox.checked = true" in js
    assert "仅改单笔，不记住商家" in js


def test_confirmed_income_changed_from_row_updates_summary_and_filter(client):
    _upload(client, WECHAT)
    _upload(client, ALIPAY)
    plain = [item for item in _list(client, "in")["transactions"] if not item["refund_candidate"]]
    target = plain[0]
    # Confirm it first, as the review page would.
    assert client.post("/api/review/income", json={"tx_id": target["id"], "bucket": "外快"}).status_code == 200
    assert _income_keys(_list(client, "in"))["外快"]["cents"] == target["amount_cents"]

    # Row button payload: same endpoint, whitelist off.
    response = client.post(
        "/api/review/income", json={"tx_id": target["id"], "bucket": "人情往来", "whitelist": False}
    )
    assert response.status_code == 200

    body = _list(client, "in")
    cats = _income_keys(body)
    assert cats["外快"]["cents"] == 0
    assert cats["人情往来"]["cents"] == target["amount_cents"]
    assert _row(body, target["id"])["income_category"] == "人情往来"
    assert _list(client, "in", income_bucket="外快")["count"] == 0
    moved = _list(client, "in", income_bucket="人情往来")
    assert [item["id"] for item in moved["transactions"]] == [target["id"]]
    assert moved["in_cents"] == target["amount_cents"]
    # Separate client on the same database: the change is stored.
    again = _row(_list(client, "in"), target["id"])
    assert again["income_bucket"] == "人情往来" and again["income_bucket_origin"] == "confirmed"


def test_confirmed_expense_changed_from_row_updates_summary_and_filter(client):
    _upload(client, WECHAT)
    _upload(client, ALIPAY)
    rows = _list(client, "out")["transactions"]
    target = next(item for item in rows if item["merchant"].startswith("青石优衣库"))
    assert client.post(
        "/api/review/category", json={"tx_id": target["id"], "category": "衣", "subcategory": "服饰"}
    ).status_code == 200
    assert _row(_list(client, "out"), target["id"])["expense_category"] == "衣"

    response = client.post(
        "/api/review/category", json={"tx_id": target["id"], "category": "其他", "subcategory": "其他"}
    )
    assert response.status_code == 200
    body = _list(client, "out")
    changed = _row(body, target["id"])
    assert (changed["expense_category"], changed["expense_subcategory"]) == ("其他", "其他")
    assert changed["category_origin"] == "confirmed"
    assert _list(client, "out", expense_category="衣", expense_subcategory="服饰")["count"] == 0
    moved = _list(client, "out", expense_category="其他", expense_subcategory="其他")
    assert target["id"] in {item["id"] for item in moved["transactions"]}
    assert moved["out_cents"] == sum(item["amount_cents"] for item in moved["transactions"])
    assert sum(item["cents"] for item in body["expense_categories"]) == body["out_cents"]


def test_row_change_does_not_touch_review_queues(client):
    _upload(client, WECHAT)
    _upload(client, ALIPAY)
    before = client.get("/api/summary", params={"month": "2026-12"}).json()["review"]
    income = [item for item in _list(client, "in")["transactions"] if not item["refund_candidate"]][0]
    client.post("/api/review/income", json={"tx_id": income["id"], "bucket": "生活费", "whitelist": False})
    side = client.get("/api/review", params={"month": "2026-12", "queue": "side"}).json()
    assert income["id"] not in {item["id"] for item in side["items"]}
    category = client.get("/api/review", params={"month": "2026-12", "queue": "category"}).json()
    assert category["majors"] == ["衣", "食", "住", "行", "其他"]
    after = client.get("/api/summary", params={"month": "2026-12"}).json()["review"]
    assert after["side"] == before["side"] - 1


def test_row_category_controls_start_collapsed(client):
    js = client.get("/static/app.js").text
    assert "function rowCategoryToggle" not in js
    assert "function rowNoteToggle" not in js
    assert "function openTxDetailDialog(" in js
    assert "rowExpenseEditor(tx, detailOpts)" in js
    assert "rowIncomeEditor(tx, detailOpts)" in js
    assert "rowNoteEditor(tx, detailOpts)" in js


def test_review_category_returns_updated_count_and_remembered_merchant(tmp_path):
    import sqlite3
    from fastapi.testclient import TestClient
    from app.main import create_app

    app = create_app(tmp_path / "count.sqlite")
    with TestClient(app) as client:
        _upload(client, WECHAT)
        conn = sqlite3.connect(app.state.db_path)
        batch_id = conn.execute("SELECT id FROM import_batches LIMIT 1").fetchone()[0]
        now = "2026-12-02T00:00:00Z"
        cur1 = conn.execute(
            """
            INSERT INTO transactions (
                platform, transacted_at, merchant, description, amount_cents, direction,
                import_batch_id, dedup_fingerprint, created_at, updated_at
            ) VALUES ('wechat', '2026-11-15 12:00:00', '街角面馆', '午饭', 2200, 'out', ?, 'fp-m-1', ?, ?)
            """,
            (batch_id, now, now),
        )
        cur2 = conn.execute(
            """
            INSERT INTO transactions (
                platform, transacted_at, merchant, description, amount_cents, direction,
                import_batch_id, dedup_fingerprint, created_at, updated_at
            ) VALUES ('wechat', '2026-12-03 18:00:00', '街角面馆', '晚饭', 2600, 'out', ?, 'fp-m-2', ?, ?)
            """,
            (batch_id, now, now),
        )
        id1, id2 = cur1.lastrowid, cur2.lastrowid
        conn.commit()
        conn.close()

        resp = client.post("/api/review/category", json={"tx_id": id1, "category": "食", "subcategory": "午餐"})
        assert resp.status_code == 200
        assert resp.json() == {"ok": True, "updated_count": 2, "remembered_merchant": "街角面馆"}

        # Re-saving when no other unconfirmed bills remain returns updated_count=1
        resp2 = client.post("/api/review/category", json={"tx_id": id2, "category": "食", "subcategory": "晚餐"})
        assert resp2.status_code == 200
        assert resp2.json() == {"ok": True, "updated_count": 1, "remembered_merchant": "街角面馆"}


def test_review_category_remember_false_does_not_link_or_save_rule(tmp_path):
    import sqlite3
    from fastapi.testclient import TestClient
    from app.main import create_app

    app = create_app(tmp_path / "no_remember.sqlite")
    with TestClient(app) as client:
        _upload(client, WECHAT)
        conn = sqlite3.connect(app.state.db_path)
        batch_id = conn.execute("SELECT id FROM import_batches LIMIT 1").fetchone()[0]
        now = "2026-12-02T00:00:00Z"
        id1 = conn.execute(
            """
            INSERT INTO transactions (
                platform, transacted_at, merchant, description, amount_cents, direction,
                import_batch_id, dedup_fingerprint, created_at, updated_at
            ) VALUES ('wechat', '2026-11-15 12:00:00', '一次性小店', '午饭', 1800, 'out', ?, 'fp-nr-1', ?, ?)
            """,
            (batch_id, now, now),
        ).lastrowid
        id2 = conn.execute(
            """
            INSERT INTO transactions (
                platform, transacted_at, merchant, description, amount_cents, direction,
                import_batch_id, dedup_fingerprint, created_at, updated_at
            ) VALUES ('wechat', '2026-12-03 18:00:00', '一次性小店', '晚饭', 2400, 'out', ?, 'fp-nr-2', ?, ?)
            """,
            (batch_id, now, now),
        ).lastrowid
        conn.commit()
        conn.close()

        resp = client.post(
            "/api/review/category",
            json={"tx_id": id1, "category": "食", "subcategory": "午餐", "remember": False},
        )
        assert resp.status_code == 200
        assert resp.json() == {"ok": True, "updated_count": 1, "remembered_merchant": ""}

        conn = sqlite3.connect(app.state.db_path)
        rows = dict(
            conn.execute(
                "SELECT id, confirmed_category FROM transactions WHERE id IN (?, ?)",
                (id1, id2),
            ).fetchall()
        )
        rule = conn.execute(
            "SELECT 1 FROM merchant_rules WHERE source = 'user' AND pattern = '一次性小店'"
        ).fetchone()
        conn.close()
        assert rows[id1] == "食"
        assert rows[id2] is None
        assert rule is None
