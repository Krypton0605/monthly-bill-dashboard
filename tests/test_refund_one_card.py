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


def _cards_mentioning(cases: list[dict], tx_id: int) -> list[dict]:
    found = []
    for item in cases:
        ids = []
        if item.get("original"):
            ids.append(item["original"]["id"])
        if item.get("refund"):
            ids.append(item["refund"]["id"])
        ids.extend(row["id"] for row in item.get("refund_returns") or [])
        ids.extend(row["id"] for row in item.get("original_candidates") or [])
        if tx_id in ids:
            found.append(item)
    return found


def test_unpaired_status_refund_and_return_are_one_card(client):
    _upload(
        client,
        [
            ("2026-08-02 10:00:00", "商户消费", "甲商家", "商品", "支出", "80.00", "零钱", "已退款(¥30.00)", "U-ORIG", "/", "/"),
            ("2026-08-04 10:00:00", "退款", "乙商家", "退款", "收入", "30.00", "零钱", "已全额退款", "U-REF", "/", "/"),
        ],
        "unpaired.xlsx",
    )
    assert client.get("/api/summary?month=2026-08").json()["spending_cents"] == 8000
    cases = _cases(client, "2026-08")
    assert len(cases) == 1
    card = cases[0]
    assert card["kind"] == "inline"
    assert card["method"] == "status_refund"
    assert [row["merchant"] for row in card["refund_returns"]] == ["乙商家"]
    assert client.get("/api/summary?month=2026-08").json()["spending_cents"] == 8000


def test_rejecting_the_status_expense_pair_does_not_reopen_a_status_card(client):
    _upload(
        client,
        [
            ("2026-07-02 10:00:00", "商户消费", "同名店", "商品", "支出", "50.00", "零钱", "已退款(¥50.00)", "R-ORIG", "/", "/"),
            ("2026-07-03 10:00:00", "退款", "同名店", "退款", "收入", "50.00", "零钱", "已全额退款", "R-REF", "/", "/"),
        ],
        "reject-status.xlsx",
    )
    cases = _cases(client, "2026-07")
    pair = next(item for item in cases if item["kind"] == "pair")
    assert client.post("/api/review/refund", json={"link_id": pair["id"], "action": "reject"}).status_code == 200
    later = _cases(client, "2026-07")
    assert [item["method"] for item in later].count("status_refund") == 0
    assert len(later) == 1
    assert later[0]["kind"] == "unmatched"
    assert client.get("/api/summary?month=2026-07").json()["spending_cents"] == 5000


def test_rejected_other_pair_does_not_leave_the_return_on_two_cards(client):
    _upload(
        client,
        [
            ("2026-05-02 10:00:00", "商户消费", "状态店", "商品", "支出", "40.00", "零钱", "已退款(¥15.00)", "A1", "/", "/"),
            ("2026-05-03 10:00:00", "商户消费", "普通店", "商品", "支出", "15.00", "零钱", "支付成功", "B1", "/", "/"),
            ("2026-05-04 10:00:00", "退款", "普通店", "退款", "收入", "15.00", "零钱", "已全额退款", "C1", "/", "/"),
        ],
        "reject-other.xlsx",
    )
    cases = _cases(client, "2026-05")
    pair = next(item for item in cases if item["kind"] == "pair")
    assert pair["original"]["merchant"] == "普通店"
    return_id = pair["refund"]["id"]
    assert client.post("/api/review/refund", json={"link_id": pair["id"], "action": "reject"}).status_code == 200
    later = _cases(client, "2026-05")
    mentioning = _cards_mentioning(later, return_id)
    assert len(mentioning) == 1
    assert client.get("/api/summary?month=2026-05").json()["spending_cents"] == 5500
