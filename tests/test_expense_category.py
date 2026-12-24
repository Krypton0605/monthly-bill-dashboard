"""Expense major summary and expense major filter in 账单明细, using fictional fixtures only."""

from pathlib import Path

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
WECHAT = FIXTURES / "wechat_2026-12_demo.xlsx"
ALIPAY = FIXTURES / "alipay_2026-12_demo.csv"
CLASSIC = FIXTURES / "alipay_classic_2026-11_demo.csv"

MAJORS = ["衣", "食", "住", "行", "其他", "未分类"]
DEC = {"start": "2026-12-01", "end": "2026-12-31"}
LAST3 = {"start": "2026-10-01", "end": "2026-12-31"}


def _upload(client, path: Path):
    response = client.post("/api/import", files={"file": (path.name, path.read_bytes())})
    assert response.status_code == 200


def _expense(client, category: str = "", rng: dict = DEC):
    params = dict(rng, direction="out")
    if category:
        params["expense_category"] = category
    response = client.get("/api/transactions", params=params)
    assert response.status_code == 200
    return response.json()


def _by_key(body):
    return {item["key"]: item for item in body["expense_categories"]}


def _confirm(client, tx_id: int, category: str, subcategory: str):
    response = client.post(
        "/api/review/category", json={"tx_id": tx_id, "category": category, "subcategory": subcategory}
    )
    assert response.status_code == 200, response.text


def _load(client):
    _upload(client, WECHAT)
    _upload(client, ALIPAY)
    _upload(client, CLASSIC)


def test_unconfirmed_expenses_stay_uncategorized_even_with_suggestions(client):
    _load(client)
    body = _expense(client)
    assert [item["key"] for item in body["expense_categories"]] == MAJORS
    assert any(item["category_origin"] == "suggested" for item in body["transactions"])
    assert all(item["expense_category"] == "未分类" for item in body["transactions"])
    cats = _by_key(body)
    assert cats["未分类"]["cents"] == body["out_cents"] == body["expense_total_cents"]
    assert cats["未分类"]["count"] == body["count"]
    assert sum(item["cents"] for item in body["expense_categories"]) == body["out_cents"]


def test_expense_category_summary_adds_up_to_expense_subtotal(client):
    _load(client)
    _confirm(client, 5, "衣", "服饰")  # 优衣库 衬衫 199.00
    _confirm(client, 3, "食", "晚餐")  # 小馆 晚餐 76.00
    _confirm(client, 4, "行", "地铁")  # 地铁 4.00
    body = _expense(client)
    cats = _by_key(body)
    assert cats["衣"]["cents"] == 19900
    assert cats["食"]["cents"] == 7600
    assert cats["行"]["cents"] == 400
    assert sum(item["cents"] for item in body["expense_categories"]) == body["out_cents"] == 106040
    assert sum(item["count"] for item in body["expense_categories"]) == body["count"]
    counted = {}
    for item in body["transactions"]:
        counted[item["expense_category"]] = counted.get(item["expense_category"], 0) + item["amount_cents"]
    for name in MAJORS:
        assert counted.get(name, 0) == cats[name]["cents"]

    last3 = _expense(client, rng=LAST3)
    assert sum(item["cents"] for item in last3["expense_categories"]) == last3["out_cents"]
    assert last3["out_cents"] == 106040 + 2850


def test_expense_category_filter_lists_only_that_major(client):
    _load(client)
    _confirm(client, 5, "衣", "服饰")
    full = _expense(client)
    clothes = _expense(client, "衣")
    assert clothes["count"] >= 1
    assert all(item["expense_category"] == "衣" for item in clothes["transactions"])
    assert clothes["out_cents"] == sum(item["amount_cents"] for item in clothes["transactions"])
    assert clothes["out_cents"] == _by_key(full)["衣"]["cents"]
    # The summary still covers every major while one major is selected.
    assert clothes["expense_categories"] == full["expense_categories"]
    assert clothes["expense_category"] == "衣"

    pending = _expense(client, "未分类")
    assert all(item["expense_category"] == "未分类" for item in pending["transactions"])
    assert pending["out_cents"] == sum(item["amount_cents"] for item in pending["transactions"])
    assert pending["count"] + clothes["count"] <= full["count"]

    empty = _expense(client, "住")
    assert empty["count"] == 0 and empty["out_cents"] == 0 and empty["transactions"] == []


def test_confirming_category_moves_amount_between_majors(client):
    _load(client)
    _confirm(client, 5, "衣", "服饰")
    target = next(item for item in _expense(client, "衣")["transactions"] if item["id"] == 5)
    # Existing backend endpoint, standing in for a change-category entry that is not built.
    _confirm(client, 5, "其他", "其他")
    cats = _by_key(_expense(client))
    assert cats["衣"]["cents"] == 0
    assert _expense(client, "衣")["count"] == 0
    moved = _expense(client, "其他")
    assert target["id"] in [item["id"] for item in moved["transactions"]]
    assert sum(item["cents"] for item in _expense(client)["expense_categories"]) == 106040


def test_confirmed_refund_separates_expense_summary_from_monthly_chart(client):
    _load(client)
    paired = client.get("/api/review?month=2026-12&queue=refund").json()["items"]
    fruit = next(item for item in paired if item["kind"] == "pair" and item["original"]["amount_cents"] == 1680)
    assert client.post("/api/review/refund", json={"link_id": fruit["id"], "action": "confirm_full"}).status_code == 200
    body = _expense(client)
    summary = client.get("/api/summary?month=2026-12").json()
    # Raw amounts: the fully refunded 16.80 expense still counts in the expense subtotal.
    assert body["out_cents"] == 106040
    assert sum(item["cents"] for item in body["expense_categories"]) == 106040
    # Monthly 衣食住行 is net of confirmed refunds.
    assert summary["spending_cents"] == 106040 - 1680


def test_expense_category_param_does_not_change_other_directions(client):
    _load(client)
    for direction in ("all", "in"):
        base = client.get("/api/transactions", params=dict(DEC, direction=direction)).json()
        with_major = client.get(
            "/api/transactions", params=dict(DEC, direction=direction, expense_category="衣")
        ).json()
        assert with_major == base
        assert "expense_categories" not in base
    bad = client.get("/api/transactions", params=dict(DEC, direction="out", expense_category="不存在"))
    assert bad.status_code == 400
    income = client.get("/api/transactions", params=dict(DEC, direction="in", expense_category="衣")).json()
    assert "income_categories" in income
    page = client.get("/").text
    assert 'id="expense-category-panel"' in page
    assert 'id="income-category-panel"' in page


def test_failed_and_closed_expenses_are_excluded_from_ledger_totals(tmp_path):
    import sqlite3
    from fastapi.testclient import TestClient
    from app.main import create_app

    app = create_app(tmp_path / "failed.sqlite")
    with TestClient(app) as client:
        _upload(client, WECHAT)
        conn = sqlite3.connect(app.state.db_path)
        batch_id = conn.execute("SELECT id FROM import_batches LIMIT 1").fetchone()[0]
        now = "2026-12-02T00:00:00Z"
        for idx, status in enumerate(("交易关闭", "支付失败", "待付款"), start=1):
            conn.execute(
                """
                INSERT INTO transactions (
                    platform, transacted_at, merchant, description, amount_cents, direction,
                    status, import_batch_id, dedup_fingerprint, created_at, updated_at
                ) VALUES ('wechat', '2026-12-02 12:00:00', '测试失败店', ?, 9900, 'out', ?, ?, ?, ?, ?)
                """,
                (status, status, batch_id, f"fp-fail-{idx}", now, now),
            )
        conn.commit()
        conn.close()

        summary = client.get("/api/summary?month=2026-12").json()
        body = _expense(client)
        failed_rows = [tx for tx in body["transactions"] if tx["merchant"] == "测试失败店"]
        assert len(failed_rows) == 3
        assert all(not tx["counts_as_spending"] for tx in failed_rows)
        # Totals and category breakdown exclude the 3 * 99.00 failed/closed/unpaid rows
        assert body["out_cents"] == body["expense_total_cents"] == summary["spending_cents"]
        assert sum(item["cents"] for item in body["expense_categories"]) == body["out_cents"]
        assert sum(item["cents"] for item in body["expense_subcategories"]) == body["out_cents"]
        # Subtotal also excludes them under direction=all
        all_body = client.get("/api/transactions", params=dict(DEC, direction="all")).json()
        assert all_body["out_cents"] == summary["spending_cents"]
