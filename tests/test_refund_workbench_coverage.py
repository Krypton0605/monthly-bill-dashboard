import io
import subprocess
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


def _cases(client, month: str) -> list[dict]:
    return client.get(f"/api/review?month={month}&queue=refund").json()["items"]


def test_unique_earlier_same_merchant_amount_is_only_suspected(client):
    _upload(
        client,
        [
            ("2026-01-05 12:00:00", "商户消费", "老面馆", "牛肉面", "支出", "16.00", "零钱", "支付成功", "EARLY-1", "/", "/"),
            ("2026-04-20 12:00:00", "退款", "老面馆", "退款", "收入", "16.00", "零钱", "已全额退款", "EARLY-R", "/", "/"),
        ],
        "early-one.xlsx",
    )
    assert client.get("/api/summary?month=2026-01").json()["spending_cents"] == 1600
    cases = _cases(client, "2026-04")
    assert len(cases) == 1
    assert cases[0]["kind"] == "pair"
    assert cases[0]["method"] == "merchant_amount_earlier"
    assert cases[0]["original"]["transacted_at"].startswith("2026-01-05")
    confirmed = client.post("/api/review/refund", json={"link_id": cases[0]["id"], "action": "confirm_full"})
    assert confirmed.status_code == 200, confirmed.text
    assert client.get("/api/summary?month=2026-01").json()["spending_cents"] == 0


def test_several_earlier_same_merchant_amounts_are_not_paired(client):
    _upload(
        client,
        [
            ("2026-01-05 12:00:00", "商户消费", "老面馆", "牛肉面", "支出", "16.00", "零钱", "支付成功", "MANY-1", "/", "/"),
            ("2026-01-08 12:00:00", "商户消费", "老面馆", "牛肉面", "支出", "16.00", "零钱", "支付成功", "MANY-2", "/", "/"),
            ("2026-04-20 12:00:00", "退款", "老面馆", "退款", "收入", "16.00", "零钱", "已全额退款", "MANY-R", "/", "/"),
        ],
        "early-many.xlsx",
    )
    cases = _cases(client, "2026-04")
    assert [item["kind"] for item in cases] == ["unmatched"]
    assert client.get("/api/summary?month=2026-01").json()["spending_cents"] == 3200


def test_recent_same_merchant_match_beats_an_older_one(client):
    _upload(
        client,
        [
            ("2026-01-05 12:00:00", "商户消费", "老面馆", "牛肉面", "支出", "16.00", "零钱", "支付成功", "NEAR-OLD", "/", "/"),
            ("2026-03-20 12:00:00", "商户消费", "老面馆", "牛肉面", "支出", "16.00", "零钱", "支付成功", "NEAR-NEW", "/", "/"),
            ("2026-04-20 12:00:00", "退款", "老面馆", "退款", "收入", "16.00", "零钱", "已全额退款", "NEAR-R", "/", "/"),
        ],
        "recent.xlsx",
    )
    pairs = [item for item in _cases(client, "2026-04") if item["kind"] == "pair"]
    assert len(pairs) == 1
    assert pairs[0]["method"] == "merchant_amount_window"
    assert pairs[0]["original"]["transacted_at"].startswith("2026-03-20")
    assert client.get("/api/summary?month=2026-03").json()["spending_cents"] == 1600


def test_status_refund_enters_review_and_is_not_deducted_until_confirmed(client):
    _upload(
        client,
        [
            ("2026-11-02 10:00:00", "商户消费", "演示书店", "一本书", "支出", "100.00", "零钱", "已退款(¥30.00)", "ST-1", "/", "/"),
            ("2026-11-03 10:00:00", "商户消费", "全额店", "商品", "支出", "40.00", "零钱", "已全额退款", "ST-2", "/", "/"),
        ],
        "status.xlsx",
    )
    assert client.get("/api/summary?month=2026-11").json()["spending_cents"] == 14000
    cases = _cases(client, "2026-11")
    assert len(cases) == 2
    partial = next(item for item in cases if item["original"]["merchant"] == "演示书店")
    full = next(item for item in cases if item["original"]["merchant"] == "全额店")
    assert partial["kind"] == "inline" and partial["method"] == "status_refund"
    assert partial["inline_refund_cents"] == 3000
    assert full["kind"] == "inline" and full["method"] == "status_refund"
    assert full["inline_refund_cents"] == 4000
    confirmed = client.post("/api/review/refund", json={"action": "confirm_inline", "tx_id": partial["original"]["id"]})
    assert confirmed.status_code == 200, confirmed.text
    assert client.get("/api/summary?month=2026-11").json()["spending_cents"] == 11000
    remaining = _cases(client, "2026-11")
    assert [item["original"]["merchant"] for item in remaining] == ["全额店"]


def test_calendar_starts_on_sunday_and_refund_link_jumps_to_the_card(client):
    script = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    calendar = script.split("function renderCalendar", 1)[1].split("function renderTotals", 1)[0]
    assert '["日", "一", "二", "三", "四", "五", "六"]' in calendar
    assert "const lead = new Date(year, month - 1, 1).getDay();" in calendar
    # 2026-12-01 is a Tuesday. Sunday is getDay() 0, so the first row has two pads.
    weekday = subprocess.check_output(
        ["node", "-e", "process.stdout.write(String(new Date(2026, 11, 1).getDay()))"],
        text=True,
    )
    assert weekday == "2"

    _upload(
        client,
        [
            ("2026-12-11 09:00:00", "商户消费", "跳转店", "商品", "支出", "18.00", "零钱", "已退款(¥6.00)", "JUMP-1", "/", "/"),
        ],
        "jump.xlsx",
    )
    day = client.get("/api/days/2026-12-11").json()["transactions"][0]
    card = _cases(client, "2026-12")[0]
    assert day["refund_candidate"] is True
    assert card["kind"] == "inline"
    assert card["original"]["id"] == day["id"]
    assert "queue=refund&tx=" in script
    assert "card.dataset.txIds = ids.join(\",\");" in script
    assert "(node.dataset.txIds || \"\").split(\",\").includes(focus)" in script
    assert "is-focus" in script
