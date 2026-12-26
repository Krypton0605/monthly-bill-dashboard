"""Month calendar, category totals, and the three placeholder review queues."""

from __future__ import annotations

import calendar
import sqlite3
from datetime import datetime

from app.categorize import is_failed_status
from app.constants import (
    INCOME_BUCKETS,
    DEFAULT_SUB,
    DIRECTION_LABELS,
    MAJORS,
    PLATFORM_LABELS,
    SUBCATEGORY_CHOICES,
    UNCATEGORIZED,
    is_allowed_subcategory,
)
from app.refunds import count_cases, list_cases, match_pending, month_bounds, open_case_tx_ids

MONTH_QUEUES = ("refund", "category", "side")


def day_bounds(day: str) -> tuple[str, str]:
    from datetime import timedelta

    start = datetime.strptime(day, "%Y-%m-%d")
    end = start + timedelta(days=1)
    return start.strftime("%Y-%m-%d %H:%M:%S"), end.strftime("%Y-%m-%d %H:%M:%S")


def _direction_label(row: sqlite3.Row) -> str:
    if row["direction"] == "neutral" and row["platform"] == "wechat":
        return "中性交易"
    return DIRECTION_LABELS.get(row["direction"], row["direction"])


def counts_as_spending(row: sqlite3.Row) -> bool:
    return row["direction"] == "out" and not is_failed_status(row["status"])


def is_offset_refund_income(row: sqlite3.Row) -> bool:
    """Income row already confirmed as offsetting an expense; excluded from income totals."""
    return row["direction"] == "in" and row["refund_match_status"] in {"confirmed", "partial"}


def net_spend_cents(row: sqlite3.Row) -> int:
    if not counts_as_spending(row):
        return 0
    offset = int(row["refund_offset_cents"] or 0)
    return max(0, int(row["amount_cents"]) - offset)


def chart_slice(row: sqlite3.Row) -> tuple[str, str, int] | None:
    """Monthly charts use confirmed categories. Unconfirmed spend stays in 未分类."""
    amount = net_spend_cents(row)
    if amount <= 0:
        return None
    category = row["confirmed_category"]
    if category not in MAJORS:
        return (UNCATEGORIZED, UNCATEGORIZED, amount)
    subcategory = row["confirmed_subcategory"]
    if not is_allowed_subcategory(category, subcategory):
        subcategory = DEFAULT_SUB.get(category)
        if subcategory is None:
            # 「行」等没有统称小类时，无效确认回落到未分类，避免捏造细分。
            return (UNCATEGORIZED, UNCATEGORIZED, amount)
    return (category, subcategory, amount)


def build_summary(conn: sqlite3.Connection, month: str) -> dict:
    match_pending(conn)
    start, end = month_bounds(month)
    rows = conn.execute(
        """
        SELECT * FROM transactions
        WHERE deleted = 0 AND transacted_at >= ? AND transacted_at < ?
        ORDER BY transacted_at, id
        """,
        (start, end),
    ).fetchall()
    year, mon = (int(part) for part in month.split("-"))
    last_day = calendar.monthrange(year, mon)[1]
    days = []
    for day in range(1, last_day + 1):
        days.append(
            {
                "date": f"{year:04d}-{mon:02d}-{day:02d}",
                "day": day,
                "spending_cents": 0,
                "side_income_cents": 0,
                "count": 0,
            }
        )
    by_date = {item["date"]: item for item in days}
    totals = {key: 0 for key in (*MAJORS, UNCATEGORIZED)}
    subtotals = {key: {} for key in MAJORS}
    for name, major in SUBCATEGORY_CHOICES:
        subtotals[major].setdefault(name, 0)
    subtotals[UNCATEGORIZED] = {UNCATEGORIZED: 0}
    side_income = []
    yuebao_income = []
    spending_total = 0
    side_total = 0
    yuebao_total = 0
    review_ids = open_case_tx_ids(conn, month)
    category_count = 0
    side_count = 0

    for row in rows:
        day_key = row["transacted_at"][:10]
        bucket = by_date.get(day_key)
        if bucket is not None:
            bucket["count"] += 1
        if _in_category_queue(row, review_ids):
            category_count += 1
        if _in_side_queue(row):
            side_count += 1
        spent = net_spend_cents(row)
        if spent and bucket is not None:
            bucket["spending_cents"] += spent
            spending_total += spent
            sliced = chart_slice(row)
            if sliced:
                category, subcategory, amount = sliced
                totals[category] += amount
                if category == UNCATEGORIZED:
                    subtotals[UNCATEGORIZED][UNCATEGORIZED] += amount
                else:
                    subtotals[category][subcategory] = subtotals[category].get(subcategory, 0) + amount
        if row["confirmed_income_bucket"] == "外快":
            side_total += row["amount_cents"]
            if bucket is not None:
                bucket["side_income_cents"] += row["amount_cents"]
            side_income.append(
                {
                    "id": row["id"],
                    "date": day_key,
                    "time": row["transacted_at"][11:16],
                    "merchant": row["merchant"],
                    "description": row["description"],
                    "amount_cents": row["amount_cents"],
                    "platform": row["platform"],
                    "platform_label": PLATFORM_LABELS.get(row["platform"], row["platform"]),
                    "user_note": row["user_note"] if "user_note" in row.keys() and row["user_note"] else "",
                }
            )
        elif row["confirmed_income_bucket"] == "余额宝收入":
            yuebao_total += row["amount_cents"]
            yuebao_income.append(
                {
                    "id": row["id"],
                    "date": day_key,
                    "time": row["transacted_at"][11:16],
                    "merchant": row["merchant"],
                    "description": row["description"],
                    "amount_cents": row["amount_cents"],
                    "platform": row["platform"],
                    "platform_label": PLATFORM_LABELS.get(row["platform"], row["platform"]),
                    "user_note": row["user_note"] if "user_note" in row.keys() and row["user_note"] else "",
                }
            )

    categories = []
    for key in (*MAJORS, UNCATEGORIZED):
        subs = [{"key": sub, "cents": cents} for sub, cents in subtotals[key].items() if cents]
        categories.append({"key": key, "cents": totals[key], "subs": subs})

    available = [
        item["month"]
        for item in conn.execute(
            """
            SELECT DISTINCT substr(transacted_at, 1, 7) AS month
            FROM transactions
            WHERE deleted = 0
            ORDER BY month
            """
        ).fetchall()
    ]
    cross_platform_open = conn.execute(
        """
        SELECT COUNT(*) AS n
        FROM suspected_duplicates AS dup
        JOIN transactions AS left_tx ON left_tx.id = dup.tx_id_a
        JOIN transactions AS right_tx ON right_tx.id = dup.tx_id_b
        WHERE dup.status = 'open'
          AND left_tx.deleted = 0 AND right_tx.deleted = 0
          AND (
            (left_tx.transacted_at >= ? AND left_tx.transacted_at < ?)
            OR (right_tx.transacted_at >= ? AND right_tx.transacted_at < ?)
          )
        """,
        (start, end, start, end),
    ).fetchone()["n"]

    return {
        "month": month,
        "transaction_count": len(rows),
        "spending_cents": spending_total,
        "side_income_cents": side_total,
        "yuebao_income_cents": yuebao_total,
        "days": days,
        "categories": categories,
        "side_income": side_income,
        "yuebao_income": yuebao_income,
        "review": _review_counts(conn, month, category_count, side_count),
        "cross_platform_open": cross_platform_open,
        "available_months": available,
        "note": "净支出已扣掉确认过的退款。没确认的分类先放在「未分类」。外快只统计已经确认的流水。余额宝收益自动记成余额宝收入，不算外快。中性交易不计入收支。",
    }


def _review_counts(conn, month: str, category_count: int, side_count: int) -> dict:
    refund_count = count_cases(conn, month)
    return {
        "total": refund_count + category_count + side_count,
        "refund": refund_count,
        "category": category_count,
        "side": side_count,
    }


def _in_category_queue(row: sqlite3.Row, review_ids: set[int]) -> bool:
    if row["id"] in review_ids or row["direction"] != "out" or is_failed_status(row["status"]):
        return False
    if row["confirmed_category"]:
        return False
    return net_spend_cents(row) > 0


def _in_side_queue(row: sqlite3.Row) -> bool:
    # Neutral / 不计收支 rows are imported but never reviewed or counted as income.
    if row["direction"] != "in" or row["confirmed_income_bucket"]:
        return False
    if row["refund_candidate"]:
        return False
    if row["refund_match_status"] in {"suspected", "confirmed", "partial"}:
        return False
    return True


def build_category_orders(conn: sqlite3.Connection, month: str, category: str, subcategory: str) -> dict:
    """Orders that make up one confirmed chart slice, using the same net-spend rules."""
    match_pending(conn)
    start, end = month_bounds(month)
    rows = conn.execute(
        """
        SELECT * FROM transactions
        WHERE deleted = 0 AND transacted_at >= ? AND transacted_at < ?
        ORDER BY transacted_at, id
        """,
        (start, end),
    ).fetchall()
    flagged = _flagged_ids(conn, [row["id"] for row in rows])
    pending_refund_ids = open_case_tx_ids(conn, month)
    items = []
    total = 0
    for row in rows:
        sliced = chart_slice(row)
        if sliced is None:
            continue
        row_category, row_subcategory, amount = sliced
        if row_category != category or row_subcategory != subcategory:
            continue
        item = serialize_tx(row, row["id"] in flagged, pending_refund_ids)
        item["net_cents"] = amount
        items.append(item)
        total += amount
    return {
        "month": month,
        "category": category,
        "subcategory": subcategory,
        "spending_cents": total,
        "count": len(items),
        "transactions": items,
    }


def build_day(conn: sqlite3.Connection, day: str) -> dict:
    match_pending(conn)
    start, end = day_bounds(day)
    rows = conn.execute(
        """
        SELECT * FROM transactions
        WHERE deleted = 0 AND transacted_at >= ? AND transacted_at < ?
        ORDER BY transacted_at, id
        """,
        (start, end),
    ).fetchall()
    flagged = _flagged_ids(conn, [row["id"] for row in rows])
    pending_refund_ids = open_case_tx_ids(conn, day[:7])
    spending = 0
    side = 0
    items = []
    for row in rows:
        spending += net_spend_cents(row)
        if row["confirmed_income_bucket"] == "外快":
            side += row["amount_cents"]
        # 中性交易仍留在库里，但不出现在当天明细。
        if row["direction"] == "neutral":
            continue
        items.append(serialize_tx(row, row["id"] in flagged, pending_refund_ids))
    return {
        "date": day,
        "spending_cents": spending,
        "side_income_cents": side,
        "transactions": items,
    }


INCOME_PENDING = "待定"


def income_category(row: sqlite3.Row) -> str:
    """Income category used for the income summary and filter.

    Only a confirmed bucket counts. Income that is not confirmed yet stays in
    待定 even when it already has a suggestion, so a suggestion is never shown
    as if it had been confirmed.
    """
    confirmed = row["confirmed_income_bucket"]
    return confirmed if confirmed in INCOME_BUCKETS else INCOME_PENDING


EXPENSE_CATEGORIES: tuple[str, ...] = (*MAJORS, UNCATEGORIZED)


def expense_category(row: sqlite3.Row) -> str:
    """Expense major used for the expense summary and filter.

    Follows the monthly 衣食住行 chart (chart_slice): only a confirmed major
    counts, so an expense that is not confirmed yet stays in 未分类 even when it
    already has a suggestion. A confirmed 「行」 whose subcategory is not valid
    and has no default falls back to 未分类 there, and does the same here.
    Unlike the chart, amounts are the raw amount_cents, not net of refunds.
    """
    category = row["confirmed_category"]
    if category not in MAJORS:
        return UNCATEGORIZED
    if not is_allowed_subcategory(category, row["confirmed_subcategory"]):
        if DEFAULT_SUB.get(category) is None:
            return UNCATEGORIZED
    return category


def expense_slice(row: sqlite3.Row) -> tuple[str, str]:
    """(major, subcategory) for the expense subcategory summary and filter.

    Same category rules as chart_slice, but independent of refunds: amounts in
    the expense summary are raw amount_cents, so fully refunded rows still count.
    """
    major = expense_category(row)
    if major == UNCATEGORIZED:
        return (UNCATEGORIZED, UNCATEGORIZED)
    subcategory = row["confirmed_subcategory"]
    if not is_allowed_subcategory(major, subcategory):
        subcategory = DEFAULT_SUB.get(major)
    return (major, (subcategory or "").strip())


def _subcategory_sort_key(major: str, subcategory: str) -> tuple[int, int, str]:
    major_index = EXPENSE_CATEGORIES.index(major)
    order = [name for name, owner in SUBCATEGORY_CHOICES if owner == major]
    if subcategory in order:
        return (major_index, order.index(subcategory), subcategory)
    return (major_index, len(order), subcategory)


def build_transactions_filter(
    conn: sqlite3.Connection,
    start_date: str,
    end_date: str,
    direction: str = "all",
    income_bucket: str = "",
    expense_category_filter: str = "",
    expense_subcategory_filter: str = "",
) -> dict:
    """List non-neutral transactions in [start_date, end_date] inclusive, filtered by direction."""
    from datetime import timedelta

    match_pending(conn)
    start_ts = f"{start_date} 00:00:00"
    end_exclusive = (datetime.strptime(end_date, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d 00:00:00")
    if direction in {"in", "out"}:
        rows = conn.execute(
            """
            SELECT * FROM transactions
            WHERE deleted = 0 AND transacted_at >= ? AND transacted_at < ?
              AND direction = ?
            ORDER BY transacted_at DESC, id DESC
            """,
            (start_ts, end_exclusive, direction),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT * FROM transactions
            WHERE deleted = 0 AND transacted_at >= ? AND transacted_at < ?
              AND direction != 'neutral'
            ORDER BY transacted_at DESC, id DESC
            """,
            (start_ts, end_exclusive),
        ).fetchall()

    flagged = _flagged_ids(conn, [row["id"] for row in rows])
    months = {row["transacted_at"][:7] for row in rows}
    pending_refund_ids: set[int] = set()
    for month in months:
        pending_refund_ids.update(open_case_tx_ids(conn, month))

    income_summary = None
    if direction == "in":
        # Same rows and same raw amount_cents as the income subtotal, excluding
        # refund rows already confirmed as offsetting an expense so they are not
        # double-counted on both the spending and income sides.
        by_bucket = {name: {"cents": 0, "count": 0} for name in INCOME_BUCKETS}
        income_total = 0
        for row in rows:
            if is_offset_refund_income(row):
                continue
            slot = by_bucket[income_category(row)]
            slot["cents"] += int(row["amount_cents"])
            slot["count"] += 1
            income_total += int(row["amount_cents"])
        income_summary = {
            "income_bucket": income_bucket or "",
            "income_total_cents": income_total,
            "income_categories": [
                {"key": name, "cents": by_bucket[name]["cents"], "count": by_bucket[name]["count"]}
                for name in INCOME_BUCKETS
            ],
        }
        if income_bucket:
            # Card counts already skip confirmed-offset refund income. Keep the
            # filtered list on the same rows so 「待定」 matches the card.
            rows = [
                row
                for row in rows
                if income_category(row) == income_bucket and not is_offset_refund_income(row)
            ]

    expense_summary = None
    if direction == "out":
        # Same rows and same raw amount_cents as the expense subtotal, excluding
        # failed/closed/unpaid rows via counts_as_spending to match overview/charts.
        by_major = {name: {"cents": 0, "count": 0} for name in EXPENSE_CATEGORIES}
        expense_total = 0
        for row in rows:
            if not counts_as_spending(row):
                continue
            slot = by_major[expense_category(row)]
            slot["cents"] += int(row["amount_cents"])
            slot["count"] += 1
            expense_total += int(row["amount_cents"])
        expense_summary = {
            "expense_category": expense_category_filter or "",
            "expense_total_cents": expense_total,
            "expense_categories": [
                {"key": name, "cents": by_major[name]["cents"], "count": by_major[name]["count"]}
                for name in EXPENSE_CATEGORIES
            ],
        }
        by_sub: dict[tuple[str, str], dict] = {}
        for row in rows:
            if not counts_as_spending(row):
                continue
            key = expense_slice(row)
            slot = by_sub.setdefault(key, {"cents": 0, "count": 0})
            slot["cents"] += int(row["amount_cents"])
            slot["count"] += 1
        expense_summary["expense_subcategory"] = expense_subcategory_filter or ""
        expense_summary["expense_subcategories"] = [
            {
                "major": major,
                "key": sub,
                "label": UNCATEGORIZED if major == UNCATEGORIZED else f"{major} / {sub}",
                "cents": by_sub[(major, sub)]["cents"],
                "count": by_sub[(major, sub)]["count"],
            }
            for major, sub in sorted(by_sub, key=lambda pair: _subcategory_sort_key(*pair))
        ]
        if expense_subcategory_filter:
            rows = [
                row
                for row in rows
                if expense_slice(row) == (expense_category_filter, expense_subcategory_filter)
            ]
        elif expense_category_filter:
            rows = [row for row in rows if expense_category(row) == expense_category_filter]

    items = []
    in_cents = 0
    out_cents = 0
    for row in rows:
        amount = int(row["amount_cents"])
        if row["direction"] == "in" and not is_offset_refund_income(row):
            in_cents += amount
        elif row["direction"] == "out" and counts_as_spending(row):
            out_cents += amount
        item = serialize_tx(row, row["id"] in flagged, pending_refund_ids)
        if direction == "in":
            item["income_category"] = income_category(row)
        elif direction == "out":
            item["expense_category"] = expense_category(row)
            item["expense_subcategory"] = expense_slice(row)[1]
        items.append(item)

    if direction == "in":
        total_cents = in_cents
    elif direction == "out":
        total_cents = out_cents
    else:
        total_cents = in_cents - out_cents

    result = {
        "start_date": start_date,
        "end_date": end_date,
        "direction": direction,
        "count": len(items),
        "in_cents": in_cents,
        "out_cents": out_cents,
        "total_cents": total_cents,
        "transactions": items,
    }
    if income_summary is not None:
        result.update(income_summary)
    if expense_summary is not None:
        result.update(expense_summary)
    return result


def build_review(conn: sqlite3.Connection, month: str, queue: str) -> dict:
    match_pending(conn)
    start, end = month_bounds(month)
    rows = conn.execute(
        """
        SELECT * FROM transactions
        WHERE deleted = 0 AND transacted_at >= ? AND transacted_at < ?
        ORDER BY transacted_at, id
        """,
        (start, end),
    ).fetchall()
    review_ids = open_case_tx_ids(conn, month)
    category_rows = [row for row in rows if _in_category_queue(row, review_ids)]
    side_rows = [row for row in rows if _in_side_queue(row)]
    counts = _review_counts(conn, month, len(category_rows), len(side_rows))
    if queue == "refund":
        items = list_cases(conn, month)
    else:
        chosen = category_rows if queue == "category" else side_rows
        flagged = _flagged_ids(conn, [row["id"] for row in chosen])
        items = [serialize_tx(row, row["id"] in flagged) for row in chosen]
    notes = {
        "refund": "先对退款。确认全额抵消后，这笔不再进当月支出，当天明细里仍可以展开。不确认就不会藏起来。",
        "category": "支出要你点过头，才会从「未分类」进到衣食住行。改一次会记住这个商户。",
        "side": "收入默认待定。只有确认成外快，才会出现在月历的外快数字里。确认成生活费或余额宝收入的不算外快，也不进衣食住行。余额宝收益会自动记成余额宝收入。中性交易（不计收支）不进入审核。",
    }
    return {
        "month": month,
        "queue": queue,
        "counts": counts,
        "items": items,
        "note": notes[queue],
        "majors": list(MAJORS),
        "subcategories": _subcategory_options(conn),
    }



def _subcategory_options(conn: sqlite3.Connection) -> list[dict]:
    options = [{"name": name, "major": major} for name, major in SUBCATEGORY_CHOICES]
    seen = {(item["name"], item["major"]) for item in options}
    rows = conn.execute(
        """
        SELECT confirmed_category AS category, confirmed_subcategory AS subcategory
        FROM transactions
        WHERE deleted = 0 AND confirmed_category IS NOT NULL AND confirmed_subcategory IS NOT NULL
        UNION
        SELECT suggested_category, suggested_subcategory
        FROM transactions
        WHERE deleted = 0 AND suggested_category IS NOT NULL AND suggested_subcategory IS NOT NULL
        UNION
        SELECT category, subcategory
        FROM merchant_rules
        WHERE source = 'user' AND enabled = 1
        """
    ).fetchall()
    for row in rows:
        name = (row["subcategory"] or "").strip()
        major = row["category"]
        if not is_allowed_subcategory(major, name):
            continue
        key = (name, major)
        if key in seen:
            continue
        seen.add(key)
        options.append({"name": name, "major": major, "custom": True})
    return options


def serialize_tx(
    row: sqlite3.Row,
    cross_platform: bool,
    pending_refund_ids: set[int] | None = None,
) -> dict:
    category = row["confirmed_category"] or row["suggested_category"]
    subcategory = row["confirmed_subcategory"] or row["suggested_subcategory"]
    if row["confirmed_category"]:
        category_origin = "confirmed"
    elif row["suggested_category"]:
        category_origin = "suggested"
    else:
        category_origin = "none"
    if row["confirmed_income_bucket"]:
        bucket = row["confirmed_income_bucket"]
        bucket_origin = "confirmed"
    else:
        bucket = row["suggested_income_bucket"]
        bucket_origin = "suggested" if bucket else "none"
    return {
        "id": row["id"],
        "platform": row["platform"],
        "platform_label": PLATFORM_LABELS.get(row["platform"], row["platform"]),
        "transacted_at": row["transacted_at"],
        "time": row["transacted_at"][11:16],
        "merchant": row["merchant"],
        "description": row["description"],
        "amount_cents": row["amount_cents"],
        "direction": row["direction"],
        "direction_label": _direction_label(row),
        "platform_category": row["platform_category"],
        "category": category,
        "subcategory": subcategory,
        "category_origin": category_origin,
        "status": row["status"],
        "income_bucket": bucket,
        "income_bucket_origin": bucket_origin,
        "counts_as_spending": counts_as_spending(row),
        "net_cents": net_spend_cents(row),
        "confidence": float(row["suggestion_confidence"] or 0),
        "cross_platform": cross_platform,
        "refund_candidate": bool(row["refund_candidate"]),
        "refund_pending": pending_refund_ids is not None and int(row["id"]) in pending_refund_ids,
        "refund_status": row["refund_match_status"],
        "refund_offset_cents": int(row["refund_offset_cents"] or 0),
        "folded": _folded(row),
        "order_id": row["order_id"],
        "remark": row["remark"] or "",
        "user_note": row["user_note"] if "user_note" in row.keys() and row["user_note"] else "",
    }


def _folded(row: sqlite3.Row) -> bool:
    status = row["refund_match_status"]
    if status != "confirmed":
        return False
    if row["direction"] == "out":
        return int(row["refund_offset_cents"] or 0) >= int(row["amount_cents"])
    return True


def _flagged_ids(conn: sqlite3.Connection, ids: list[int]) -> set[int]:
    if not ids:
        return set()
    placeholders = ",".join("?" for _ in ids)
    query = f"""
        SELECT dup.tx_id_a, dup.tx_id_b
        FROM suspected_duplicates AS dup
        JOIN transactions AS left_tx ON left_tx.id = dup.tx_id_a
        JOIN transactions AS right_tx ON right_tx.id = dup.tx_id_b
        WHERE dup.status = 'open'
          AND left_tx.deleted = 0 AND right_tx.deleted = 0
          AND (dup.tx_id_a IN ({placeholders}) OR dup.tx_id_b IN ({placeholders}))
    """
    found: set[int] = set()
    for row in conn.execute(query, (*ids, *ids)).fetchall():
        found.add(row["tx_id_a"])
        found.add(row["tx_id_b"])
    return found
