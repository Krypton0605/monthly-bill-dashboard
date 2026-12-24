"""Expense subcategory summary and subcategory filter in 账单明细, fictional fixtures only."""

import sqlite3
from pathlib import Path

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
WECHAT = FIXTURES / "wechat_2026-12_demo.xlsx"
ALIPAY = FIXTURES / "alipay_2026-12_demo.csv"
CLASSIC = FIXTURES / "alipay_classic_2026-11_demo.csv"
DEC = {"start": "2026-12-01", "end": "2026-12-31"}
LAST3 = {"start": "2026-10-01", "end": "2026-12-31"}


def _upload(client, path: Path):
    assert client.post("/api/import", files={"file": (path.name, path.read_bytes())}).status_code == 200


def _load(client):
    for path in (WECHAT, ALIPAY, CLASSIC):
        _upload(client, path)


def _confirm(client, tx_id, category, subcategory):
    response = client.post(
        "/api/review/category", json={"tx_id": tx_id, "category": category, "subcategory": subcategory}
    )
    assert response.status_code == 200, response.text


def _expense(client, major="", sub="", rng=DEC, direction="out", **extra):
    params = dict(rng, direction=direction, **extra)
    if major:
        params["expense_category"] = major
    if sub:
        params["expense_subcategory"] = sub
    response = client.get("/api/transactions", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def _subs(body):
    return {(item["major"], item["key"]): item for item in body["expense_subcategories"]}


def _confirm_mix(client):
    _confirm(client, 5, "衣", "服饰")
    _confirm(client, 28, "衣", "其他")  # 布衣馆 围巾 89.00 -> 衣 / 其他
    _confirm(client, 3, "食", "晚餐")
    _confirm(client, 8, "食", "其他")  # 瑞幸 15.00 -> 食 / 其他
    _confirm(client, 2, "食", "自己写的小类")  # custom subcategory kept as typed
    _confirm(client, 6, "住", "日用")
    _confirm(client, 4, "行", "地铁")
    _confirm(client, 10, "其他", "学习")  # also confirms the other 书店 rows


def test_unconfirmed_expenses_have_no_suggested_subcategory(client):
    _load(client)
    body = _expense(client)
    assert [(s["major"], s["key"]) for s in body["expense_subcategories"]] == [("未分类", "未分类")]
    assert body["expense_subcategories"][0]["cents"] == body["out_cents"]
    assert all(item["expense_subcategory"] == "未分类" for item in body["transactions"])


def test_subcategories_add_up_to_major_and_to_expense_subtotal(client):
    _load(client)
    _confirm_mix(client)
    for rng in (DEC, LAST3):
        body = _expense(client, rng=rng)
        majors = {item["key"]: item["cents"] for item in body["expense_categories"]}
        per_major = {}
        for item in body["expense_subcategories"]:
            per_major[item["major"]] = per_major.get(item["major"], 0) + item["cents"]
        for major, cents in majors.items():
            assert per_major.get(major, 0) == cents, major
        assert sum(item["cents"] for item in body["expense_subcategories"]) == body["out_cents"]
        assert sum(item["cents"] for item in body["expense_categories"]) == body["out_cents"]
        assert sum(item["count"] for item in body["expense_subcategories"]) == body["count"]
    subs = _subs(_expense(client))
    assert subs[("衣", "服饰")]["cents"] == 19900
    assert subs[("衣", "其他")]["cents"] == 8900
    assert subs[("食", "其他")]["cents"] == 1500
    assert subs[("食", "自己写的小类")]["cents"] == 1800
    assert subs[("食", "自己写的小类")]["label"] == "食 / 自己写的小类"
    assert subs[("其他", "学习")]["cents"] == 3600 + 8600 + 8600


def test_major_summary_unchanged_by_subcategory_support(client):
    _load(client)
    _confirm_mix(client)
    body = _expense(client)
    assert [item["key"] for item in body["expense_categories"]] == ["衣", "食", "住", "行", "其他", "未分类"]
    clothes = _expense(client, "衣")
    assert clothes["expense_categories"] == body["expense_categories"]
    assert clothes["expense_subcategories"] == body["expense_subcategories"]
    assert all(item["expense_category"] == "衣" for item in clothes["transactions"])
    assert clothes["out_cents"] == 19900 + 8900


def test_subcategory_filter_lists_only_that_subcategory(client):
    _load(client)
    _confirm_mix(client)
    full = _expense(client)
    subs = _subs(full)
    for (major, sub), item in subs.items():
        body = _expense(client, major, sub)
        assert all(
            row["expense_category"] == major and row["expense_subcategory"] == sub
            for row in body["transactions"]
        ), (major, sub)
        assert body["count"] == item["count"]
        assert body["out_cents"] == sum(row["amount_cents"] for row in body["transactions"]) == item["cents"]
        assert body["expense_subcategory"] == sub

    # 「其他」 under 衣 and under 食 stay separate.
    clothes_other = _expense(client, "衣", "其他")
    food_other = _expense(client, "食", "其他")
    assert [row["id"] for row in clothes_other["transactions"]] == [28]
    assert clothes_other["out_cents"] == 8900
    assert [row["id"] for row in food_other["transactions"]] == [8]
    assert food_other["out_cents"] == 1500

    empty = _expense(client, "住", "水费")
    assert empty["count"] == 0 and empty["out_cents"] == 0


def test_subcategory_without_major_or_outside_expenses_is_ignored(client):
    _load(client)
    _confirm_mix(client)
    base = _expense(client)
    only_sub = client.get("/api/transactions", params=dict(DEC, direction="out", expense_subcategory="其他")).json()
    assert only_sub["transactions"] == base["transactions"]
    for direction in ("all", "in"):
        plain = client.get("/api/transactions", params=dict(DEC, direction=direction)).json()
        with_sub = client.get(
            "/api/transactions",
            params=dict(DEC, direction=direction, expense_category="衣", expense_subcategory="其他"),
        ).json()
        assert with_sub == plain
        assert "expense_subcategories" not in plain
    page = client.get("/").text
    assert 'id="expense-subcategory-block"' in page
    assert 'data-expense-view=' not in page


def test_invalid_confirmed_subcategory_follows_chart_rules(client, tmp_path):
    _load(client)
    _confirm(client, 4, "行", "地铁")
    _confirm(client, 5, "衣", "服饰")
    db = tmp_path / "ledger.sqlite"
    with sqlite3.connect(db) as conn:
        # Legacy rows: confirmed major with a subcategory that is no longer valid.
        conn.execute("UPDATE transactions SET confirmed_subcategory = '交通' WHERE id = 4")
        conn.execute("UPDATE transactions SET confirmed_subcategory = NULL WHERE id = 5")
    body = _expense(client)
    subs = _subs(body)
    by_id = {row["id"]: row for row in body["transactions"]}
    # 「行」 has no default subcategory, so it falls back to 未分类, as in the monthly chart.
    assert by_id[4]["expense_category"] == "未分类"
    assert by_id[4]["expense_subcategory"] == "未分类"
    # 「衣」 falls back to its default subcategory 服饰.
    assert by_id[5]["expense_category"] == "衣"
    assert by_id[5]["expense_subcategory"] == "服饰"
    assert subs[("衣", "服饰")]["cents"] == 19900
    majors = {item["key"]: item["cents"] for item in body["expense_categories"]}
    per_major = {}
    for item in body["expense_subcategories"]:
        per_major[item["major"]] = per_major.get(item["major"], 0) + item["cents"]
    for major, cents in majors.items():
        assert per_major.get(major, 0) == cents
