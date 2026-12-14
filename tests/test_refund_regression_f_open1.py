import io

from openpyxl import Workbook


def _wechat(rows) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(
        [
            "交易时间",
            "交易类型",
            "交易对方",
            "商品",
            "收/支",
            "金额(元)",
            "支付方式",
            "当前状态",
            "交易单号",
            "商户单号",
            "备注",
        ]
    )
    for row in rows:
        sheet.append(list(row))
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _upload(client, rows, name: str):
    response = client.post("/api/import", files={"file": (name, _wechat(rows))}, data={"password": ""})
    assert response.status_code == 200, response.text


def _cases(client, month: str) -> list:
    return client.get(f"/api/review?month={month}&queue=refund").json()["items"]


def _setup_late_shared_order_at_sixty(client):
    """Same path as E: status confirmed, late R1 rematched to 订单店, spend stays 60.00."""
    _upload(
        client,
        [
            ("2026-02-01 10:00:00", "商户消费", "订单店", "商品", "支出", "60.00", "零钱", "已退款(¥25.00)", "OA", "SHARED", "/"),
            ("2026-02-10 10:00:00", "商户消费", "其他店", "商品", "支出", "25.00", "零钱", "支付成功", "OB", "SHARED", "/"),
        ],
        "status-first.xlsx",
    )
    status = next(item for item in _cases(client, "2026-02") if item["kind"] == "inline")
    assert (
        client.post(
            "/api/review/refund",
            json={"action": "confirm_inline", "tx_id": status["original"]["id"]},
        ).status_code
        == 200
    )
    assert client.get("/api/summary?month=2026-02").json()["spending_cents"] == 6000

    _upload(
        client,
        [
            ("2026-02-11 10:00:00", "退款", "订单店", "退款", "收入", "25.00", "零钱", "已全额退款", "R1", "SHARED", "/"),
        ],
        "return-later.xlsx",
    )
    pair = next(
        item
        for item in _cases(client, "2026-02")
        if item["kind"] == "pair" and item["refund"]["order_id"] == "R1"
    )
    assert pair["original"]["merchant"] == "订单店"
    return pair


def test_reject_rematch_then_confirm_other_store_stays_sixty(client):
    """F: reject R1↔订单店, then confirm R1↔其他店 — spend must stay 60.00."""
    pair = _setup_late_shared_order_at_sixty(client)
    rejected = client.post("/api/review/refund", json={"link_id": pair["id"], "action": "reject"})
    assert rejected.status_code == 200, rejected.text
    assert client.get("/api/summary?month=2026-02").json()["spending_cents"] == 6000

    other = next(
        item
        for item in _cases(client, "2026-02")
        if item["kind"] == "pair" and item["refund"]["order_id"] == "R1"
    )
    assert other["original"]["merchant"] == "其他店"
    confirmed = client.post(
        "/api/review/refund",
        json={"link_id": other["id"], "action": "partial", "amount": "25.00"},
    )
    assert confirmed.status_code == 200, confirmed.text
    assert client.get("/api/summary?month=2026-02").json()["spending_cents"] == 6000


def test_partial_ten_on_rematch_stays_sixty(client):
    """F: partial 10.00 on R1↔订单店 only links; spend stays 60.00."""
    pair = _setup_late_shared_order_at_sixty(client)
    confirmed = client.post(
        "/api/review/refund",
        json={"link_id": pair["id"], "action": "partial", "amount": "10.00"},
    )
    assert confirmed.status_code == 200, confirmed.text
    assert client.get("/api/summary?month=2026-02").json()["spending_cents"] == 6000


def test_open1_no_shared_order_late_return_deducts_again(client):
    """OPEN-1: no shared order, status first, late return — final spend stays 25.00."""
    _upload(
        client,
        [
            ("2026-05-02 10:00:00", "商户消费", "状态店", "商品", "支出", "40.00", "零钱", "已退款(¥15.00)", "A1", "/", "/"),
        ],
        "status-only.xlsx",
    )
    assert client.get("/api/summary?month=2026-05").json()["spending_cents"] == 4000
    status = next(item for item in _cases(client, "2026-05") if item["kind"] == "inline")
    assert (
        client.post(
            "/api/review/refund",
            json={"action": "confirm_inline", "tx_id": status["original"]["id"]},
        ).status_code
        == 200
    )
    assert client.get("/api/summary?month=2026-05").json()["spending_cents"] == 2500

    _upload(
        client,
        [
            ("2026-05-03 10:00:00", "商户消费", "普通店", "商品", "支出", "15.00", "零钱", "支付成功", "B1", "/", "/"),
            ("2026-05-04 10:00:00", "退款", "普通店", "退款", "收入", "15.00", "零钱", "已全额退款", "C1", "/", "/"),
        ],
        "late-pair.xlsx",
    )
    assert client.get("/api/summary?month=2026-05").json()["spending_cents"] == 4000
    pair = next(item for item in _cases(client, "2026-05") if item["kind"] == "pair")
    assert pair["original"]["merchant"] == "普通店"
    assert (
        client.post(
            "/api/review/refund",
            json={"link_id": pair["id"], "action": "partial", "amount": "15.00"},
        ).status_code
        == 200
    )
    assert client.get("/api/summary?month=2026-05").json()["spending_cents"] == 2500
