"""Display and count consistency: pending income filter, export labels, order refunds."""

import io
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app.main import create_app

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
WECHAT = FIXTURES / "wechat_2026-12_demo.xlsx"
ALIPAY = FIXTURES / "alipay_2026-12_demo.csv"
DEC = {"start": "2026-12-01", "end": "2026-12-31"}
ROOT = Path(__file__).resolve().parents[1]


def _upload(client, path: Path) -> None:
    response = client.post("/api/import", files={"file": (path.name, path.read_bytes())})
    assert response.status_code == 200, response.text


def _confirm_demo_refunds(client) -> None:
    items = client.get("/api/review?month=2026-12&queue=refund").json()["items"]
    assert len(items) == 2
    for item in items:
        response = client.post("/api/review/refund", json={"link_id": item["id"], "action": "confirm_full"})
        assert response.status_code == 200, response.text


def test_pending_income_filter_excludes_offset_refunds(client):
    _upload(client, WECHAT)
    _upload(client, ALIPAY)
    _confirm_demo_refunds(client)

    income = client.get("/api/transactions", params=dict(DEC, direction="in")).json()
    offset_ids = {
        item["id"]
        for item in income["transactions"]
        if item["refund_status"] in {"confirmed", "partial"}
    }
    pending_card = next(item for item in income["income_categories"] if item["key"] == "待定")

    assert income["count"] == 6
    assert len(offset_ids) == 2
    assert income["in_cents"] == 35800
    assert pending_card["count"] == 4
    assert pending_card["cents"] == 35800

    pending = client.get(
        "/api/transactions", params=dict(DEC, direction="in", income_bucket="待定")
    ).json()
    assert pending["count"] == pending_card["count"] == 4
    assert pending["in_cents"] == pending_card["cents"] == 35800
    assert {item["id"] for item in pending["transactions"]}.isdisjoint(offset_ids)
    assert all(item["income_category"] == "待定" for item in pending["transactions"])
    # Unfiltered income still lists the offset refunds so the page can mark 退款 / 已冲减.
    assert offset_ids.issubset({item["id"] for item in income["transactions"]})


def test_range_export_marks_unconfirmed_suggested_expense_categories(client):
    _upload(client, WECHAT)
    _upload(client, ALIPAY)

    expenses = client.get("/api/transactions", params=dict(DEC, direction="out")).json()
    fruit = next(
        item
        for item in expenses["transactions"]
        if item["category_origin"] == "suggested" and item["subcategory"] == "水果"
    )
    dinner = next(item for item in expenses["transactions"] if item["amount_cents"] == 7600)

    markdown = client.get("/api/export/range/markdown", params=dict(DEC, direction="out"))
    assert markdown.status_code == 200
    assert "未分类（建议：食 / 水果）" in markdown.text
    assert "| 食 / 水果 |" not in markdown.text
    fruit_line = next(line for line in markdown.text.splitlines() if fruit["merchant"] in line and "水果" in line)
    assert "未分类（建议：食 / 水果）" in fruit_line
    assert fruit_line.split("|")[7].strip() == f"{fruit['amount_cents'] // 100}.{fruit['amount_cents'] % 100:02d}"

    excel = client.get("/api/export/range/excel", params=dict(DEC, direction="out"))
    assert excel.status_code == 200
    workbook = load_workbook(io.BytesIO(excel.content))
    labels = [row[5] for row in workbook["明细"].iter_rows(min_row=2, values_only=True)]
    assert "未分类（建议：食 / 水果）" in labels
    assert "食 / 水果" not in labels

    confirmed = client.post(
        "/api/review/category",
        json={"tx_id": dinner["id"], "category": "食", "subcategory": "晚餐", "remember": False},
    )
    assert confirmed.status_code == 200, confirmed.text
    after = client.get("/api/export/range/markdown", params=dict(DEC, direction="out")).text
    dinner_line = next(line for line in after.splitlines() if "晚餐两人餐" in line)
    assert "| 食 / 晚餐 |" in dinner_line
    assert "未分类（建议：食 / 晚餐）" not in dinner_line
    assert "未分类（建议：食 / 水果）" in after


def test_category_orders_annotate_refund_against_net_header(tmp_path):
    app = create_app(tmp_path / "orders.sqlite")
    with TestClient(app) as client:
        _upload(client, WECHAT)
        expenses = client.get("/api/transactions", params=dict(DEC, direction="out")).json()
        dinner = next(item for item in expenses["transactions"] if item["amount_cents"] == 7600)
        confirmed = client.post(
            "/api/review/category",
            json={"tx_id": dinner["id"], "category": "食", "subcategory": "晚餐", "remember": False},
        )
        assert confirmed.status_code == 200, confirmed.text

        # Partial refund on the demo 76.00 dinner: header stays net; the page shows net with the original struck through.
        with sqlite3.connect(app.state.db_path) as conn:
            conn.execute(
                "UPDATE transactions SET refund_offset_cents = 1000, refund_match_status = 'partial' WHERE id = ?",
                (dinner["id"],),
            )

        orders = client.get(
            "/api/category-orders",
            params={"month": "2026-12", "category": "食", "subcategory": "晚餐"},
        ).json()
        assert orders["count"] == 1
        assert orders["spending_cents"] == 6600
        row = orders["transactions"][0]
        assert row["amount_cents"] == 7600
        assert row["refund_offset_cents"] == 1000
        assert row["net_cents"] == 6600

        fruit = next(item for item in expenses["transactions"] if item["amount_cents"] == 1680)
        fruit_confirmed = client.post(
            "/api/review/category",
            json={"tx_id": fruit["id"], "category": "食", "subcategory": "水果", "remember": False},
        )
        assert fruit_confirmed.status_code == 200, fruit_confirmed.text
        with sqlite3.connect(app.state.db_path) as conn:
            conn.execute(
                "UPDATE transactions SET refund_offset_cents = 1680, refund_match_status = 'confirmed' WHERE id = ?",
                (fruit["id"],),
            )
        full = client.get(
            "/api/category-orders",
            params={"month": "2026-12", "category": "食", "subcategory": "水果"},
        ).json()
        # Fully refunded spend stays out of the net header.
        assert full["spending_cents"] == 0
        assert full["count"] == 0

    js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    load_orders = js.split("async function loadOrders()", 1)[1].split("function shiftMonth", 1)[0]
    item_fn = js.split("function transactionItem(", 1)[1].split("let ledgerSubcategories", 1)[0]
    assert "orderNet: true" in load_orders
    assert "detailModal: true" in load_orders
    assert "inOrders: true" in load_orders
    detail_fn = js.split("function renderTxDetailBody(", 1)[1].split("async function openTxDetailDialog(", 1)[0]
    assert "options.orderNet" in detail_fn
    assert "money-original" in detail_fn
    assert "money.textContent = yuan(net);" in item_fn
    assert 'original.className = "money-original";' in item_fn
    assert "original.textContent = yuan(tx.amount_cents);" in item_fn
    # Full refunds use the same net + struck-through original presentation.
    assert "Math.max(0, Number(tx.net_cents ?? (tx.amount_cents - tx.refund_offset_cents)))" in item_fn
    assert "（退款 ${yuan(tx.refund_offset_cents)}，计入 ${yuan(net)}）" not in js
    # 清单页 keeps its existing refund note and wraps it below the amount.
    assert 'refundNote.className = "meta money-refund";' in item_fn
    assert "（已退款）" in item_fn
    assert "（退款 ¥${yuan(tx.refund_offset_cents)}）" in item_fn
    css = (ROOT / "app" / "static" / "styles.css").read_text(encoding="utf-8")
    assert ".tx.tx-dated { grid-template-columns: 92px minmax(0, 1fr) 112px; }" in css
    assert ".tx .money .money-refund {" in css
    assert "display: block;" in css.split(".tx .money .money-refund {", 1)[1].split("}", 1)[0]
    assert "#orders-list .tx .money-original" in css
    assert ".detail-amount .money-original" in css
    assert "text-decoration: line-through;" in css
    original_css = css.split("#orders-list .tx .money-original", 1)[1].split("}", 1)[0]
    assert "white-space: nowrap;" in original_css
    assert "#orders-list .tx .money { white-space: normal; }" not in css
