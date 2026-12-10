"""Month export. Uses the same confirmed net as the home charts."""

from __future__ import annotations

import io
import sqlite3

from openpyxl import Workbook

from app.reporting import build_summary


def export_markdown(conn: sqlite3.Connection, month: str) -> str:
    summary = build_summary(conn, month)
    review = summary["review"]
    lines = [
        f"# {month.replace('-', '年')}月账单整理",
        "",
        f"支出净额：{_yuan(summary['spending_cents'])} 元",
        f"已确认外快：{_yuan(summary['side_income_cents'])} 元",
        f"余额宝收入：{_yuan(summary.get('yuebao_income_cents', 0))} 元",
        (
            f"待审核：退款 {review['refund']}，分类 {review['category']}，收入 {review['side']}，"
            f"合计 {review['total']}。"
        ),
        "",
        summary["note"],
        "",
        "## 每日净支出",
        "",
        "| 日期 | 净支出（元） | 已确认外快（元） |",
        "| --- | ---: | ---: |",
    ]
    for day in summary["days"]:
        if day["spending_cents"] or day["side_income_cents"] or day["count"]:
            lines.append(
                f"| {day['date']} | {_yuan(day['spending_cents'])} | {_yuan(day['side_income_cents'])} |"
            )
    lines.extend(["", "## 衣食住行", "", "| 分类 | 金额（元） |", "| --- | ---: |"])
    for item in summary["categories"]:
        lines.append(f"| {item['key']} | {_yuan(item['cents'])} |")
        for sub in item["subs"]:
            lines.append(f"| {item['key']} / {sub['key']} | {_yuan(sub['cents'])} |")
    lines.extend(["", "## 外快", ""])
    if summary["side_income"]:
        lines.extend(["| 日期 | 对方 | 说明 | 金额（元） |", "| --- | --- | --- | ---: |"])
        for item in summary["side_income"]:
            lines.append(
                f"| {item['date']} | {_md_cell(item['merchant'] or '（无对方）')} | {_md_cell(item['description'] or '')} | {_yuan(item['amount_cents'])} |"
            )
    else:
        lines.append("这个月还没有已确认的外快。")
    lines.extend(["", "## 余额宝收入", ""])
    if summary.get("yuebao_income"):
        lines.extend(["| 日期 | 对方 | 说明 | 金额（元） |", "| --- | --- | --- | ---: |"])
        for item in summary["yuebao_income"]:
            lines.append(
                f"| {item['date']} | {_md_cell(item['merchant'] or '（无对方）')} | {_md_cell(item['description'] or '')} | {_yuan(item['amount_cents'])} |"
            )
    else:
        lines.append("这个月还没有余额宝收入。")
    lines.append("")
    return "\n".join(lines)


def export_excel(conn: sqlite3.Connection, month: str) -> bytes:
    summary = build_summary(conn, month)
    review = summary["review"]
    workbook = Workbook()
    daily = workbook.active
    daily.title = "每日"
    daily.append(["日期", "净支出（元）", "已确认外快（元）", "笔数"])
    for day in summary["days"]:
        daily.append([day["date"], _yuan(day["spending_cents"]), _yuan(day["side_income_cents"]), day["count"]])
    categories = workbook.create_sheet("分类")
    categories.append(["分类", "小类", "金额（元）"])
    for item in summary["categories"]:
        categories.append([item["key"], "", _yuan(item["cents"])])
        for sub in item["subs"]:
            categories.append([item["key"], sub["key"], _yuan(sub["cents"])])
    side = workbook.create_sheet("外快")
    side.append(["日期", "对方", "说明", "金额（元）", "平台"])
    for item in summary["side_income"]:
        side.append([item["date"], item["merchant"], item["description"], _yuan(item["amount_cents"]), item["platform_label"]])
    yuebao = workbook.create_sheet("余额宝收入")
    yuebao.append(["日期", "对方", "说明", "金额（元）", "平台"])
    for item in summary.get("yuebao_income") or []:
        yuebao.append([item["date"], item["merchant"], item["description"], _yuan(item["amount_cents"]), item["platform_label"]])
    note = workbook.create_sheet("说明")
    note.append(["月份", month])
    note.append(["支出净额（元）", _yuan(summary["spending_cents"])])
    note.append(["已确认外快（元）", _yuan(summary["side_income_cents"])])
    note.append(["余额宝收入（元）", _yuan(summary.get("yuebao_income_cents", 0))])
    note.append(["待审核退款", review["refund"]])
    note.append(["待审核分类", review["category"]])
    note.append(["待审核收入", review["side"]])
    note.append(["待审核合计", review["total"]])
    note.append(["说明", summary["note"]])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _md_cell(text: str) -> str:
    return text.replace("\r\n", " ").replace("\n", " ").replace("\r", " ").replace("|", "\\|")


def _yuan(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    cents = abs(int(cents))
    return f"{sign}{cents // 100}.{cents % 100:02d}"
