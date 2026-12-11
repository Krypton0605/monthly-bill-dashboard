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


def _cards_mentioning(cases: list[dict], order_id: str) -> list[dict]:
    found = []
    for item in cases:
        ids = []
        if item.get("original"):
            ids.append(item["original"]["order_id"])
        if item.get("refund"):
            ids.append(item["refund"]["order_id"])
        ids.extend(row["order_id"] for row in item.get("refund_returns") or [])
        ids.extend(row["order_id"] for row in item.get("original_candidates") or [])
        if order_id in ids:
            found.append(item)
    return found


def _confirm_deductions(client, month: str) -> None:
    """Confirm every pair and status card. Stop when none remain."""
    for _ in range(6):
        acted = False
        for item in _cases(client, month):
            if item["kind"] == "pair":
                amount = f"{item['refund']['amount_cents'] / 100:.2f}"
                response = client.post(
                    "/api/review/refund",
                    json={"link_id": item["id"], "action": "partial", "amount": amount},
                )
            elif item["kind"] == "inline":
                response = client.post(
                    "/api/review/refund",
                    json={"action": "confirm_inline", "tx_id": item["original"]["id"]},
                )
            else:
                continue
            assert response.status_code == 200, response.text
            acted = True
            break
        if not acted:
            return
    raise AssertionError("退款卡片确认没有收敛")


def test_shared_order_return_is_subtracted_once(client):
    """R1 matches 订单店 by order number and must not also pair with 其他店."""
    _upload(
        client,
        [
            ("2026-02-01 10:00:00", "商户消费", "订单店", "商品", "支出", "60.00", "零钱", "已退款(¥25.00)", "OA", "SHARED", "/"),
            ("2026-02-10 10:00:00", "商户消费", "其他店", "商品", "支出", "25.00", "零钱", "支付成功", "OB", "SHARED", "/"),
            ("2026-02-11 10:00:00", "退款", "订单店", "退款", "收入", "25.00", "零钱", "已全额退款", "R1", "SHARED", "/"),
            ("2026-02-12 10:00:00", "退款", "订单店", "另一笔", "收入", "25.00", "零钱", "已全额退款", "R2", "R2M", "/"),
        ],
        "shared-order.xlsx",
    )
    assert client.get("/api/summary?month=2026-02").json()["spending_cents"] == 8500
    mentioned = _cards_mentioning(_cases(client, "2026-02"), "R1")
    assert len(mentioned) == 1
    card = mentioned[0]
    assert card["kind"] == "inline"
    assert card["original"]["merchant"] == "订单店"
    assert card["refund_return_unclear"] is False
    assert card["refund_return_note"] == "订单号对上了这笔退回。"
    assert [row["order_id"] for row in card["refund_returns"]] == ["R1"]
    _confirm_deductions(client, "2026-02")
    assert client.get("/api/summary?month=2026-02").json()["spending_cents"] == 6000
    assert _cards_mentioning(_cases(client, "2026-02"), "R1") == []


def test_late_shared_order_return_links_without_a_second_deduction(client):
    """Confirm the status refund first. The return imported later must not deduct again."""
    _upload(
        client,
        [
            ("2026-02-01 10:00:00", "商户消费", "订单店", "商品", "支出", "60.00", "零钱", "已退款(¥25.00)", "OA", "SHARED", "/"),
            ("2026-02-10 10:00:00", "商户消费", "其他店", "商品", "支出", "25.00", "零钱", "支付成功", "OB", "SHARED", "/"),
        ],
        "status-first.xlsx",
    )
    assert client.get("/api/summary?month=2026-02").json()["spending_cents"] == 8500
    status = next(item for item in _cases(client, "2026-02") if item["kind"] == "inline")
    confirmed = client.post(
        "/api/review/refund",
        json={"action": "confirm_inline", "tx_id": status["original"]["id"]},
    )
    assert confirmed.status_code == 200, confirmed.text
    assert client.get("/api/summary?month=2026-02").json()["spending_cents"] == 6000

    _upload(
        client,
        [
            ("2026-02-11 10:00:00", "退款", "订单店", "退款", "收入", "25.00", "零钱", "已全额退款", "R1", "SHARED", "/"),
        ],
        "return-later.xlsx",
    )
    pair = next(item for item in _cases(client, "2026-02") if item["kind"] == "pair" and item["refund"]["order_id"] == "R1")
    assert pair["original"]["merchant"] == "订单店"
    assert pair["original"]["order_id"] == "OA"
    linked = client.post(
        "/api/review/refund",
        json={"link_id": pair["id"], "action": "partial", "amount": "25.00"},
    )
    assert linked.status_code == 200, linked.text
    assert client.get("/api/summary?month=2026-02").json()["spending_cents"] == 6000
    other = client.get("/api/days/2026-02-10").json()["transactions"][0]
    assert other["order_id"] == "OB"
    assert other["refund_offset_cents"] == 0

    _upload(
        client,
        [
            ("2026-02-20 10:00:00", "退款", "订单店", "另一笔", "收入", "20.00", "零钱", "已全额退款", "R20", "SHARED", "/"),
        ],
        "different-amount.xlsx",
    )
    later = next(item for item in _cases(client, "2026-02") if item["kind"] == "pair" and item["refund"]["order_id"] == "R20")
    recorded = client.post(
        "/api/review/refund",
        json={"link_id": later["id"], "action": "partial", "amount": "20.00"},
    )
    assert recorded.status_code == 200, recorded.text
    assert client.get("/api/summary?month=2026-02").json()["spending_cents"] == 4000


def test_paired_return_without_shared_order_is_not_a_second_status_card(client):
    """A 15 yuan return paired with 普通店 must not also be confirmed on 状态店."""
    _upload(
        client,
        [
            ("2026-05-02 10:00:00", "商户消费", "状态店", "商品", "支出", "40.00", "零钱", "已退款(¥15.00)", "A1", "/", "/"),
            ("2026-05-03 10:00:00", "商户消费", "普通店", "商品", "支出", "15.00", "零钱", "支付成功", "B1", "/", "/"),
            ("2026-05-04 10:00:00", "退款", "普通店", "退款", "收入", "15.00", "零钱", "已全额退款", "C1", "/", "/"),
        ],
        "amount-only.xlsx",
    )
    assert client.get("/api/summary?month=2026-05").json()["spending_cents"] == 5500
    cases = _cases(client, "2026-05")
    mentioned = _cards_mentioning(cases, "C1")
    assert len(mentioned) == 1
    assert mentioned[0]["kind"] == "pair"
    assert mentioned[0]["original"]["merchant"] == "普通店"
    assert all(item["kind"] != "inline" for item in cases)
    _confirm_deductions(client, "2026-05")
    assert client.get("/api/summary?month=2026-05").json()["spending_cents"] == 4000
    assert _cards_mentioning(_cases(client, "2026-05"), "C1") == []
