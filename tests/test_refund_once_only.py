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
    return response.json()


def _confirm_status(client, month: str) -> None:
    cases = client.get(f"/api/review?month={month}&queue=refund").json()["items"]
    inline = next(item for item in cases if item["kind"] == "inline" and item["method"] == "status_refund")
    confirmed = client.post(
        "/api/review/refund",
        json={"action": "confirm_inline", "tx_id": inline["original"]["id"]},
    )
    assert confirmed.status_code == 200, confirmed.text


def _confirm_partial(client, month: str, amount: str) -> None:
    cases = client.get(f"/api/review?month={month}&queue=refund").json()["items"]
    pair = next(item for item in cases if item["kind"] == "pair" and item["refund"]["amount_cents"] == int(round(float(amount) * 100)))
    confirmed = client.post(
        "/api/review/refund",
        json={"link_id": pair["id"], "action": "partial", "amount": amount},
    )
    assert confirmed.status_code == 200, confirmed.text


def test_status_refund_confirmed_before_the_return_is_not_subtracted_twice(client):
    """Importing the expense and its return separately must not deduct the same 30 twice."""
    _upload(
        client,
        [
            ("2026-11-02 10:00:00", "商户消费", "演示书店", "一本书", "支出", "100.00", "零钱", "已退款(¥30.00)", "S-ORIG", "S-SHARED", "/"),
        ],
        "status-first.xlsx",
    )
    assert client.get("/api/summary?month=2026-11").json()["spending_cents"] == 10000
    _confirm_status(client, "2026-11")
    assert client.get("/api/summary?month=2026-11").json()["spending_cents"] == 7000

    _upload(
        client,
        [
            ("2026-11-20 10:00:00", "退款", "演示书店", "退款", "收入", "30.00", "零钱", "已全额退款", "S-RET", "S-SHARED", "/"),
        ],
        "return-later.xlsx",
    )
    _confirm_partial(client, "2026-11", "30.00")
    assert client.get("/api/summary?month=2026-11").json()["spending_cents"] == 7000

    _upload(
        client,
        [
            ("2026-11-28 10:00:00", "退款", "演示书店", "第二次退款", "收入", "20.00", "零钱", "已全额退款", "S-LATER", "S-SHARED", "/"),
        ],
        "later-refund.xlsx",
    )
    _confirm_partial(client, "2026-11", "20.00")
    assert client.get("/api/summary?month=2026-11").json()["spending_cents"] == 5000


def test_importing_status_refund_and_return_together_still_subtracts_once(client):
    _upload(
        client,
        [
            ("2026-10-02 10:00:00", "商户消费", "一起店", "商品", "支出", "100.00", "零钱", "已退款(¥30.00)", "T-ORIG", "T-SHARED", "/"),
            ("2026-10-03 10:00:00", "退款", "一起店", "退款", "收入", "30.00", "零钱", "已全额退款", "T-RET", "T-SHARED", "/"),
        ],
        "together.xlsx",
    )
    cases = client.get("/api/review?month=2026-10&queue=refund").json()["items"]
    assert [item["kind"] for item in cases] == ["pair"]
    assert client.get("/api/summary?month=2026-10").json()["spending_cents"] == 10000
    _confirm_partial(client, "2026-10", "30.00")
    assert client.get("/api/summary?month=2026-10").json()["spending_cents"] == 7000


def test_full_status_refund_stays_subtracted_once_when_the_return_arrives(client):
    _upload(
        client,
        [
            ("2026-09-02 10:00:00", "商户消费", "全额店", "商品", "支出", "40.00", "零钱", "已全额退款", "F-ORIG", "F-SHARED", "/"),
        ],
        "full.xlsx",
    )
    _confirm_status(client, "2026-09")
    assert client.get("/api/summary?month=2026-09").json()["spending_cents"] == 0
    _upload(
        client,
        [
            ("2026-09-05 10:00:00", "退款", "全额店", "退款", "收入", "40.00", "零钱", "已全额退款", "F-RET", "F-SHARED", "/"),
        ],
        "full-return.xlsx",
    )
    cases = client.get("/api/review?month=2026-09&queue=refund").json()["items"]
    assert all(item["kind"] != "pair" for item in cases)
    assert client.get("/api/summary?month=2026-09").json()["spending_cents"] == 0
