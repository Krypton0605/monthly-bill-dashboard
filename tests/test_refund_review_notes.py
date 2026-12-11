import io

from openpyxl import Workbook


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


def _reject_only_pair(client, month: str) -> None:
    pair = next(item for item in _cases(client, month) if item["kind"] == "pair")
    assert client.post("/api/review/refund", json={"link_id": pair["id"], "action": "reject"}).status_code == 200


def test_rejected_earlier_original_is_not_guessed_again(client):
    _upload(
        client,
        [
            ("2026-01-02 10:00:00", "商户消费", "老店", "商品", "支出", "18.00", "零钱", "支付成功", "E-ORIG", "/", "/"),
            ("2026-04-02 10:00:00", "退款", "老店", "退款", "收入", "18.00", "零钱", "已全额退款", "E-REF", "/", "/"),
        ],
        "earlier.xlsx",
    )
    assert _cases(client, "2026-04")[0]["method"] == "merchant_amount_earlier"
    _reject_only_pair(client, "2026-04")
    later = _cases(client, "2026-04")
    assert len(later) == 1
    assert later[0]["kind"] == "unmatched"
    assert later[0]["original_candidates"] == []
    assert "没有找到" in later[0]["original_note"]


def test_rejected_recent_original_is_not_guessed_again(client):
    _upload(
        client,
        [
            ("2026-05-01 10:00:00", "商户消费", "近店", "商品", "支出", "19.00", "零钱", "支付成功", "W-ORIG", "/", "/"),
            ("2026-05-02 10:00:00", "退款", "近店", "退款", "收入", "19.00", "零钱", "已全额退款", "W-REF", "/", "/"),
        ],
        "window.xlsx",
    )
    _reject_only_pair(client, "2026-05")
    later = _cases(client, "2026-05")
    assert later[0]["original_candidates"] == []
    assert "没有找到" in later[0]["original_note"]

    _upload(
        client,
        [
            ("2026-05-10 10:00:00", "商户消费", "订单店", "商品", "支出", "30.00", "零钱", "支付成功", "O-ORIG", "O-SHARED", "/"),
            ("2026-05-11 10:00:00", "退款", "订单店", "退款", "收入", "30.00", "零钱", "已全额退款", "O-RET", "O-SHARED", "/"),
        ],
        "order.xlsx",
    )
    pair = next(item for item in _cases(client, "2026-05") if item["kind"] == "pair")
    assert pair["method"] == "merchant_order"
    assert client.post("/api/review/refund", json={"link_id": pair["id"], "action": "reject"}).status_code == 200
    order_card = next(item for item in _cases(client, "2026-05") if item["refund"]["order_id"] == "O-RET")
    assert order_card["original_candidates"] == []
    assert "没有找到" in order_card["original_note"]


def test_unique_order_match_wins_over_another_same_merchant_return(client):
    _upload(
        client,
        [
            ("2026-02-01 10:00:00", "商户消费", "订单店", "商品", "支出", "60.00", "零钱", "已退款(¥25.00)", "OA", "SHARED", "/"),
            ("2026-02-10 10:00:00", "商户消费", "其他店", "商品", "支出", "25.00", "零钱", "支付成功", "OB", "SHARED", "/"),
            ("2026-02-11 10:00:00", "退款", "订单店", "退款", "收入", "25.00", "零钱", "已全额退款", "R1", "SHARED", "/"),
            ("2026-02-12 10:00:00", "退款", "订单店", "另一笔", "收入", "25.00", "零钱", "已全额退款", "R2", "R2M", "/"),
        ],
        "order-note.xlsx",
    )
    inline = next(item for item in _cases(client, "2026-02") if item["kind"] == "inline" and item["original"]["merchant"] == "订单店")
    assert inline["refund_return_unclear"] is False
    assert inline["refund_return_note"] == "订单号对上了这笔退回。"
    assert [row["order_id"] for row in inline["refund_returns"]] == ["R1"]
