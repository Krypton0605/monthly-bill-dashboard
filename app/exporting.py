"""Month export. Uses the same confirmed net as the home charts."""

from __future__ import annotations

import io
import sqlite3

from app.constants import DIRECTION_LABELS
from app.reporting import build_summary, build_transactions_filter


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
        lines.extend(["| 日期 | 对方 | 说明 | 金额（元） | 备注 |", "| --- | --- | --- | ---: | --- |"])
        for item in summary["side_income"]:
            lines.append(
                f"| {item['date']} | {_md_cell(item['merchant'] or '（无对方）')} | {_md_cell(item['description'] or '')} | {_yuan(item['amount_cents'])} | {_md_cell(item.get('user_note') or '')} |"
            )
    else:
        lines.append("这个月还没有已确认的外快。")
    lines.extend(["", "## 余额宝收入", ""])
    if summary.get("yuebao_income"):
        lines.extend(["| 日期 | 对方 | 说明 | 金额（元） | 备注 |", "| --- | --- | --- | ---: | --- |"])
        for item in summary["yuebao_income"]:
            lines.append(
                f"| {item['date']} | {_md_cell(item['merchant'] or '（无对方）')} | {_md_cell(item['description'] or '')} | {_yuan(item['amount_cents'])} | {_md_cell(item.get('user_note') or '')} |"
            )
    else:
        lines.append("这个月还没有余额宝收入。")
    lines.append("")
    return "\n".join(lines)


def export_excel(conn: sqlite3.Connection, month: str) -> bytes:
    from openpyxl import Workbook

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
    side.append(["日期", "对方", "说明", "金额（元）", "平台", "备注"])
    for item in summary["side_income"]:
        side.append([item["date"], item["merchant"], item["description"], _yuan(item["amount_cents"]), item["platform_label"], item.get("user_note") or ""])
    yuebao = workbook.create_sheet("余额宝收入")
    yuebao.append(["日期", "对方", "说明", "金额（元）", "平台", "备注"])
    for item in summary.get("yuebao_income") or []:
        yuebao.append([item["date"], item["merchant"], item["description"], _yuan(item["amount_cents"]), item["platform_label"], item.get("user_note") or ""])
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


def _range_export_data(
    conn: sqlite3.Connection,
    start_date: str,
    end_date: str,
    direction: str = "all",
    income_bucket: str = "",
    expense_category: str = "",
    expense_subcategory: str = "",
) -> dict:
    data = build_transactions_filter(
        conn,
        start_date,
        end_date,
        direction,
        income_bucket,
        expense_category,
        expense_subcategory,
    )
    net_spending_cents = sum(
        int(item["net_cents"])
        for item in data["transactions"]
        if item["direction"] == "out" and item["counts_as_spending"]
    )
    data["net_spending_cents"] = net_spending_cents
    return data


def _tx_category_label(item: dict) -> str:
    if item["direction"] == "out":
        suggested = (
            f"{item['category']} / {item['subcategory'] or '其他'}" if item["category"] else ""
        )
        if item.get("category_origin") == "confirmed" and item["category"]:
            return suggested
        if suggested:
            return f"未分类（建议：{suggested}）"
        return "未分类"
    if item["income_bucket_origin"] == "confirmed" and item["income_bucket"]:
        return item["income_bucket"]
    if item["income_bucket"]:
        return f"待定（建议：{item['income_bucket']}）"
    return "待定"


def _tx_status_note(item: dict) -> str:
    notes: list[str] = []
    if item["direction"] == "out" and not item["counts_as_spending"]:
        notes.append("未计入")
    if item["direction"] == "in" and item["refund_status"] in {"confirmed", "partial"}:
        notes.append("退款 / 已冲减")
    if item["direction"] == "out" and item["refund_offset_cents"] > 0:
        if item["refund_offset_cents"] >= item["amount_cents"]:
            notes.append("已退款")
        else:
            notes.append(f"退款 ¥{_yuan(item['refund_offset_cents'])}")
    return "、".join(notes)


def _range_summary_lines(data: dict) -> list[str]:
    direction_text = "全部收支" if data["direction"] == "all" else DIRECTION_LABELS.get(data["direction"], data["direction"])
    lines = [
        f"范围：{data['start_date']} 至 {data['end_date']}（{direction_text}）",
        f"明细笔数：{data['count']} 笔",
        f"支出净额（已扣确认退款，不含失败/关闭单）：{_yuan(data['net_spending_cents'])} 元",
        f"支出原始合计（不含失败/关闭单）：{_yuan(data['out_cents'])} 元",
        f"收入合计（不含已冲减退款）：{_yuan(data['in_cents'])} 元",
    ]
    return lines


def export_range_markdown(
    conn: sqlite3.Connection,
    start_date: str,
    end_date: str,
    direction: str = "all",
    income_bucket: str = "",
    expense_category: str = "",
    expense_subcategory: str = "",
) -> str:
    data = _range_export_data(
        conn, start_date, end_date, direction, income_bucket, expense_category, expense_subcategory
    )
    lines = [f"# {start_date} 至 {end_date} 账单导出", ""]
    lines.extend(_range_summary_lines(data))
    lines.extend(
        [
            "",
            "口径说明：支出净额已扣掉确认过的退款，并排除交易关闭、支付失败、待付款流水；明细中保留这些流水并标注「未计入」。已确认冲减的退款保留原始退回金额并标注「退款 / 已冲减」，不计入收入合计。",
            "",
            "## 明细",
            "",
        ]
    )
    if data["transactions"]:
        lines.extend(
            [
                "| 时间 | 平台 | 类型 | 对方 | 说明 | 分类 | 金额（元） | 状态标注 | 备注 |",
                "| --- | --- | --- | --- | --- | --- | ---: | --- | --- |",
            ]
        )
        for item in data["transactions"]:
            lines.append(
                "| "
                + " | ".join(
                    [
                        item["transacted_at"],
                        _md_cell(item["platform_label"]),
                        _md_cell(item["direction_label"]),
                        _md_cell(item["merchant"] or "（无对方）"),
                        _md_cell(item["description"] or ""),
                        _md_cell(_tx_category_label(item)),
                        _yuan(item["amount_cents"]),
                        _md_cell(_tx_status_note(item)),
                        _md_cell(item.get("user_note") or ""),
                    ]
                )
                + " |"
            )
    else:
        lines.append("这个范围内没有符合条件的账单。")
    lines.append("")
    return "\n".join(lines)


def export_range_excel(
    conn: sqlite3.Connection,
    start_date: str,
    end_date: str,
    direction: str = "all",
    income_bucket: str = "",
    expense_category: str = "",
    expense_subcategory: str = "",
) -> bytes:
    data = _range_export_data(
        conn, start_date, end_date, direction, income_bucket, expense_category, expense_subcategory
    )
    from openpyxl import Workbook

    workbook = Workbook()
    summary = workbook.active
    summary.title = "汇总"
    summary.append(["项目", "值"])
    summary.append(["开始日期", data["start_date"]])
    summary.append(["结束日期", data["end_date"]])
    summary.append(["收支类型", "全部" if data["direction"] == "all" else DIRECTION_LABELS.get(data["direction"], data["direction"])])
    summary.append(["明细笔数", data["count"]])
    summary.append(["支出净额（元）", _yuan(data["net_spending_cents"])])
    summary.append(["支出原始合计（元）", _yuan(data["out_cents"])])
    summary.append(["收入合计（元）", _yuan(data["in_cents"])])
    summary.append(
        [
            "口径说明",
            "支出净额已扣确认退款，排除交易关闭/支付失败/待付款；明细保留标注。已冲减退款不计入收入合计。",
        ]
    )
    detail = workbook.create_sheet("明细")
    detail.append(["时间", "平台", "类型", "对方", "说明", "分类", "金额（元）", "净支出（元）", "状态标注", "备注"])
    for item in data["transactions"]:
        net_val = _yuan(item["net_cents"]) if item["direction"] == "out" and item["counts_as_spending"] else ""
        detail.append(
            [
                item["transacted_at"],
                item["platform_label"],
                item["direction_label"],
                item["merchant"] or "（无对方）",
                item["description"] or "",
                _tx_category_label(item),
                _yuan(item["amount_cents"]),
                net_val,
                _tx_status_note(item),
                item.get("user_note") or "",
            ]
        )
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
