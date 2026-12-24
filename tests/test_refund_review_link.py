import io
from pathlib import Path

from openpyxl import Workbook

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


def _day(client, day: str) -> list[dict]:
    return client.get(f"/api/days/{day}").json()["transactions"]


def _review_ids(client, month: str) -> set[int]:
    ids: set[int] = set()
    for item in client.get(f"/api/review?month={month}&queue=refund").json()["items"]:
        if item.get("original"):
            ids.add(item["original"]["id"])
        if item.get("refund"):
            ids.add(item["refund"]["id"])
    return ids


def test_refund_link_only_when_the_review_card_exists(client):
    _upload(
        client,
        [
            ("2026-06-02 10:00:00", "商户消费", "无金额店", "商品", "支出", "12.00", "零钱", "已退款", "N1", "/", "/"),
            ("2026-06-03 10:00:00", "商户消费", "退款中店", "商品", "支出", "13.00", "零钱", "退款中", "N2", "/", "/"),
            ("2026-06-04 10:00:00", "商户消费", "关闭店", "商品", "支出", "14.00", "零钱", "退款关闭", "N3", "/", "/"),
            ("2026-06-05 10:00:00", "商户消费", "有金额店", "商品", "支出", "15.00", "零钱", "已退款(¥4.00)", "N4", "/", "/"),
            ("2026-06-10 10:00:00", "商户消费", "拒绝店", "商品", "支出", "22.00", "零钱", "支付成功", "RJ-O", "/", "/"),
            ("2026-06-11 10:00:00", "退款", "拒绝店", "退款", "收入", "22.00", "零钱", "已全额退款", "RJ-R", "/", "/"),
        ],
        "links.xlsx",
    )
    queued = _review_ids(client, "2026-06")
    no_amount = _day(client, "2026-06-02")[0]
    pending = _day(client, "2026-06-03")[0]
    closed = _day(client, "2026-06-04")[0]
    stated = _day(client, "2026-06-05")[0]
    for tx in (no_amount, pending, closed):
        assert tx["id"] not in queued
        assert tx["refund_pending"] is False
    assert stated["id"] in queued
    assert stated["refund_pending"] is True

    cases = client.get("/api/review?month=2026-06&queue=refund").json()["items"]
    pair = next(item for item in cases if item["kind"] == "pair")
    assert client.post("/api/review/refund", json={"link_id": pair["id"], "action": "reject"}).status_code == 200
    expense = _day(client, "2026-06-10")[0]
    returned = _day(client, "2026-06-11")[0]
    queued = _review_ids(client, "2026-06")
    assert expense["id"] not in queued
    assert expense["refund_pending"] is False
    assert returned["id"] in queued
    assert returned["refund_pending"] is True

    script = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    assert "tx.refund_pending" in script
    assert "queue=refund&tx=" in script
    html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
    assert "app.js?v=43" in html
