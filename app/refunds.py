"""Suggest refund pairs and apply a confirmation. Nothing is hidden before the user confirms."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

from app.categorize import is_failed_status, normalize_merchant
from app.db import utc_now

WINDOW = timedelta(days=45)
METHOD_LABELS = {
    "order_id": "交易单号对上了",
    "merchant_order": "商家订单号对上了",
    "merchant_amount_window": "商户、金额和时间接近，只是疑似",
    "inline_column": "账单里写了成功退款，确认后才从支出里扣",
}


class ReviewError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def match_pending(conn: sqlite3.Connection) -> int:
    """Insert suspected links. Confirmed and rejected pairs are left alone."""
    created = 0
    refunds = conn.execute(
        """
        SELECT * FROM transactions
        WHERE direction = 'in' AND refund_candidate = 1
        ORDER BY transacted_at, id
        """
    ).fetchall()
    for refund in refunds:
        if _blocking_link(conn, int(refund["id"])):
            continue
        found = _find_original(conn, refund)
        if found is None:
            continue
        original, method = found
        now = utc_now()
        cursor = conn.execute(
            """
            INSERT OR IGNORE INTO refund_links (
                original_tx_id, refund_tx_id, status, method, offset_cents, note, created_at, updated_at
            ) VALUES (?, ?, 'suspected', ?, NULL, '', ?, ?)
            """,
            (int(original["id"]), int(refund["id"]), method, now, now),
        )
        if cursor.rowcount:
            created += 1
        _mark_suspected(conn, int(original["id"]), int(refund["id"]), method, now)
    return created


def list_cases(conn: sqlite3.Connection, month: str) -> list[dict]:
    start, end = _month_bounds(month)
    cases = []
    links = conn.execute(
        """
        SELECT link.*, original_tx.transacted_at AS original_at, refund_tx.transacted_at AS refund_at
        FROM refund_links AS link
        JOIN transactions AS original_tx ON original_tx.id = link.original_tx_id
        JOIN transactions AS refund_tx ON refund_tx.id = link.refund_tx_id
        WHERE link.status = 'suspected'
          AND (
            (original_tx.transacted_at >= ? AND original_tx.transacted_at < ?)
            OR (refund_tx.transacted_at >= ? AND refund_tx.transacted_at < ?)
          )
        ORDER BY refund_tx.transacted_at, link.id
        """,
        (start, end, start, end),
    ).fetchall()
    for link in links:
        original = conn.execute("SELECT * FROM transactions WHERE id = ?", (link["original_tx_id"],)).fetchone()
        refund = conn.execute("SELECT * FROM transactions WHERE id = ?", (link["refund_tx_id"],)).fetchone()
        cases.append(
            {
                "id": int(link["id"]),
                "kind": "pair",
                "status": link["status"],
                "method": link["method"],
                "method_label": METHOD_LABELS.get(link["method"], link["method"]),
                "original": _brief(original),
                "refund": _brief(refund),
            }
        )
    unmatched = conn.execute(
        """
        SELECT * FROM transactions
        WHERE direction = 'in' AND refund_candidate = 1
          AND transacted_at >= ? AND transacted_at < ?
          AND id NOT IN (
            SELECT refund_tx_id FROM refund_links
            WHERE status IN ('suspected', 'confirmed', 'partial')
          )
        ORDER BY transacted_at, id
        """,
        (start, end),
    ).fetchall()
    for row in unmatched:
        cases.append(
            {
                "id": None,
                "kind": "unmatched",
                "status": "pending",
                "method": "",
                "method_label": "还没有对上原单",
                "original": None,
                "refund": _brief(row),
            }
        )
    for row in _inline_refund_rows(conn, start, end):
        stated = int(row["refunded_amount_cents"] or 0)
        cases.append(
            {
                "id": int(row["id"]),
                "kind": "inline",
                "status": "pending",
                "method": "inline_column",
                "method_label": METHOD_LABELS["inline_column"],
                "original": _brief(row),
                "refund": None,
                "inline_refund_cents": stated,
            }
        )
    return cases


def count_cases(conn: sqlite3.Connection, month: str) -> int:
    return len(list_cases(conn, month))


def open_case_tx_ids(conn: sqlite3.Connection, month: str) -> set[int]:
    ids: set[int] = set()
    for case in list_cases(conn, month):
        if case["original"]:
            ids.add(int(case["original"]["id"]))
        if case["refund"]:
            ids.add(int(case["refund"]["id"]))
    return ids


def confirm_full(conn: sqlite3.Connection, link_id: int) -> None:
    link, original, refund = _load_link(conn, link_id)
    if link["status"] != "suspected":
        raise ReviewError("这笔退款已经处理过了。")
    remaining = _remaining_cents(original)
    if remaining <= 0:
        raise ReviewError("这笔原支出已经全额抵消过了。")
    if int(refund["amount_cents"]) < remaining:
        raise ReviewError("退回的金额小于原支出，请改用部分退款并填写金额。")
    _apply_offset(conn, link, original, refund, remaining, "confirmed")


def confirm_partial(conn: sqlite3.Connection, link_id: int, offset_cents: int) -> None:
    link, original, refund = _load_link(conn, link_id)
    if link["status"] != "suspected":
        raise ReviewError("这笔退款已经处理过了。")
    if offset_cents <= 0:
        raise ReviewError("部分退款金额要大于 0。")
    if offset_cents > int(refund["amount_cents"]):
        raise ReviewError("部分退款不能超过这笔退回的金额。")
    existing = int(original["refund_offset_cents"] or 0)
    remaining = _remaining_cents(original)
    if remaining <= 0:
        raise ReviewError("这笔原支出已经全额抵消过了。")
    if offset_cents > remaining:
        msg = "部分退款不能超过剩余可抵消的支出。" if existing > 0 else "部分退款不能超过原来的支出。"
        raise ReviewError(msg)
    if offset_cents == remaining:
        _apply_offset(conn, link, original, refund, offset_cents, "confirmed")
        return
    _apply_offset(conn, link, original, refund, offset_cents, "partial")


def confirm_inline(conn: sqlite3.Connection, tx_id: int) -> None:
    """Deduct the classic export's 成功退款 column only after the user confirms."""
    row = _load_inline(conn, tx_id)
    stated = int(row["refunded_amount_cents"] or 0)
    remaining = _remaining_cents(row)
    if remaining <= 0:
        raise ReviewError("这笔原支出已经全额抵消过了。")
    offset = min(stated, remaining)
    status = "confirmed" if offset >= int(row["amount_cents"]) else "partial"
    now = utc_now()
    conn.execute(
        """
        UPDATE transactions
        SET refund_offset_cents = ?,
            refund_match_status = ?,
            refund_candidate = 1,
            refund_match_method = 'inline_column',
            updated_at = ?
        WHERE id = ?
        """,
        (int(row["refund_offset_cents"] or 0) + offset, status, now, tx_id),
    )


def dismiss_inline(conn: sqlite3.Connection, tx_id: int) -> None:
    """Leave the full expense in spending. The inline refund is not a deduction."""
    row = _load_inline(conn, tx_id)
    conn.execute(
        """
        UPDATE transactions
        SET refund_candidate = 0,
            refund_match_status = 'rejected',
            refund_match_method = 'inline_column',
            updated_at = ?
        WHERE id = ?
        """,
        (utc_now(), int(row["id"])),
    )


def _load_inline(conn: sqlite3.Connection, tx_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
    if row is None or row["direction"] != "out":
        raise ReviewError("没有找到这笔带退款金额的支出。")
    if int(row["refunded_amount_cents"] or 0) <= 0:
        raise ReviewError("这笔账单没有写出成功退款金额。")
    if row["refund_match_status"] in {"confirmed", "partial", "rejected"} or int(row["refund_offset_cents"] or 0) > 0:
        raise ReviewError("这笔退款已经处理过了。")
    return row


def _inline_refund_rows(conn: sqlite3.Connection, start: str, end: str) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT * FROM transactions
        WHERE direction = 'out'
          AND ifnull(refunded_amount_cents, 0) > 0
          AND ifnull(refund_offset_cents, 0) = 0
          AND refund_match_status NOT IN ('confirmed', 'partial', 'rejected')
          AND transacted_at >= ? AND transacted_at < ?
          AND id NOT IN (
            SELECT original_tx_id FROM refund_links
            WHERE status IN ('suspected', 'confirmed', 'partial')
          )
        ORDER BY transacted_at, id
        """,
        (start, end),
    ).fetchall()


def dismiss_unmatched(conn: sqlite3.Connection, tx_id: int) -> None:
    row = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
    if row is None:
        raise ReviewError("没有找到这笔退款流水。")
    if row["direction"] != "in" or not row["refund_candidate"]:
        raise ReviewError("这笔流水当前不在退款待审核队列里。")
    if _blocking_link(conn, tx_id):
        raise ReviewError("这笔退款已经有配对记录，请先处理对应卡片。")
    conn.execute(
        """
        UPDATE transactions
        SET refund_candidate = 0, refund_match_status = 'rejected',
            refund_match_tx_id = NULL, updated_at = ?
        WHERE id = ?
        """,
        (utc_now(), tx_id),
    )


def reject_link(conn: sqlite3.Connection, link_id: int) -> None:
    link, original, refund = _load_link(conn, link_id)
    if link["status"] != "suspected":
        raise ReviewError("这笔退款已经处理过了。")
    now = utc_now()
    conn.execute(
        "UPDATE refund_links SET status = 'rejected', updated_at = ? WHERE id = ?",
        (now, link_id),
    )
    for tx_id in (int(original["id"]), int(refund["id"])):
        still = conn.execute(
            """
            SELECT id FROM refund_links
            WHERE status = 'suspected' AND id != ? AND (original_tx_id = ? OR refund_tx_id = ?)
            """,
            (link_id, tx_id, tx_id),
        ).fetchone()
        if still is None:
            conn.execute(
                """
                UPDATE transactions
                SET refund_match_status = 'rejected', refund_match_tx_id = NULL, updated_at = ?
                WHERE id = ?
                """,
                (now, tx_id),
            )


def _apply_offset(conn, link, original, refund, offset_cents: int, status: str) -> None:
    now = utc_now()
    total_offset = min(int(original["amount_cents"]), int(original["refund_offset_cents"] or 0) + offset_cents)
    conn.execute(
        """
        UPDATE refund_links
        SET status = ?, offset_cents = ?, updated_at = ?
        WHERE id = ?
        """,
        (status, offset_cents, now, int(link["id"])),
    )
    conn.execute(
        """
        UPDATE transactions
        SET refund_match_status = ?, refund_match_tx_id = ?, refund_offset_cents = ?,
            refund_match_method = ?, updated_at = ?
        WHERE id = ?
        """,
        (status, int(refund["id"]), total_offset, link["method"], now, int(original["id"])),
    )
    conn.execute(
        """
        UPDATE transactions
        SET refund_match_status = ?, refund_match_tx_id = ?, refund_candidate = 1,
            refund_match_method = ?, updated_at = ?
        WHERE id = ?
        """,
        (status, int(original["id"]), link["method"], now, int(refund["id"])),
    )


def _remaining_cents(original: sqlite3.Row) -> int:
    return max(0, int(original["amount_cents"]) - int(original["refund_offset_cents"] or 0))


def _load_link(conn, link_id: int):
    link = conn.execute("SELECT * FROM refund_links WHERE id = ?", (link_id,)).fetchone()
    if link is None:
        raise ReviewError("没有找到这条待确认的退款。")
    original = conn.execute("SELECT * FROM transactions WHERE id = ?", (link["original_tx_id"],)).fetchone()
    refund = conn.execute("SELECT * FROM transactions WHERE id = ?", (link["refund_tx_id"],)).fetchone()
    return link, original, refund


def _blocking_link(conn, refund_id: int) -> bool:
    row = conn.execute(
        """
        SELECT id FROM refund_links
        WHERE refund_tx_id = ? AND status IN ('suspected', 'confirmed', 'partial')
        """,
        (refund_id,),
    ).fetchone()
    return row is not None


def _rejected_originals(conn, refund_id: int) -> set[int]:
    rows = conn.execute(
        "SELECT original_tx_id FROM refund_links WHERE refund_tx_id = ? AND status = 'rejected'",
        (refund_id,),
    ).fetchall()
    return {int(row["original_tx_id"]) for row in rows}


def _find_original(conn, refund) -> tuple[sqlite3.Row, str] | None:
    rejected = _rejected_originals(conn, int(refund["id"]))
    merchant_order = (refund["merchant_order_id"] or "").strip()
    order_id = (refund["order_id"] or "").strip()
    if merchant_order:
        rows = _eligible_originals(
            conn.execute(
                """
                SELECT * FROM transactions
                WHERE id != ? AND platform = ? AND direction = 'out' AND merchant_order_id = ?
                  AND refund_match_status != 'confirmed'
                """,
                (refund["id"], refund["platform"], merchant_order),
            ).fetchall(),
            rejected,
        )
        if rows:
            return _closest(rows, refund), "merchant_order"
    if order_id:
        rows = _eligible_originals(
            conn.execute(
                """
                SELECT * FROM transactions
                WHERE id != ? AND platform = ? AND direction = 'out'
                  AND (order_id = ? OR merchant_order_id = ?)
                  AND refund_match_status != 'confirmed'
                """,
                (refund["id"], refund["platform"], order_id, order_id),
            ).fetchall(),
            rejected,
        )
        if rows:
            return _closest(rows, refund), "order_id"
    merchant = normalize_merchant(refund["merchant"])
    if not merchant:
        return None
    when = _parse_time(refund["transacted_at"])
    low = (when - WINDOW).strftime("%Y-%m-%d %H:%M:%S")
    high = (when + timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
    candidates = _eligible_originals(
        conn.execute(
            """
            SELECT * FROM transactions
            WHERE id != ? AND platform = ? AND direction = 'out'
              AND amount_cents = ?
              AND transacted_at >= ? AND transacted_at <= ?
              AND refund_match_status != 'confirmed'
            """,
            (refund["id"], refund["platform"], refund["amount_cents"], low, high),
        ).fetchall(),
        rejected,
    )
    rows = [row for row in candidates if normalize_merchant(row["merchant"]) == merchant]
    if not rows:
        return None
    return _closest(rows, refund), "merchant_amount_window"


def _eligible_originals(rows, rejected: set[int]):
    return [
        row
        for row in rows
        if int(row["id"]) not in rejected
        and not is_failed_status(row["status"])
        and _remaining_cents(row) > 0
    ]


def _closest(rows, refund):
    target = _parse_time(refund["transacted_at"])
    return min(rows, key=lambda row: abs((_parse_time(row["transacted_at"]) - target).total_seconds()))


def _mark_suspected(conn, original_id: int, refund_id: int, method: str, now: str) -> None:
    conn.execute(
        """
        UPDATE transactions
        SET refund_candidate = 1, refund_match_status = 'suspected',
            refund_match_tx_id = ?, refund_match_method = ?, updated_at = ?
        WHERE id = ? AND refund_match_status NOT IN ('confirmed', 'partial')
        """,
        (refund_id, method, now, original_id),
    )
    conn.execute(
        """
        UPDATE transactions
        SET refund_candidate = 1, refund_match_status = 'suspected',
            refund_match_tx_id = ?, refund_match_method = ?, updated_at = ?
        WHERE id = ? AND refund_match_status NOT IN ('confirmed', 'partial')
        """,
        (original_id, method, now, refund_id),
    )


def _brief(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    return {
        "id": int(row["id"]),
        "platform": row["platform"],
        "transacted_at": row["transacted_at"],
        "time": row["transacted_at"][11:16],
        "merchant": row["merchant"],
        "description": row["description"],
        "amount_cents": int(row["amount_cents"]),
        "refund_offset_cents": int(row["refund_offset_cents"] or 0),
        "remaining_cents": max(0, int(row["amount_cents"]) - int(row["refund_offset_cents"] or 0)),
        "direction": row["direction"],
        "order_id": row["order_id"],
        "merchant_order_id": row["merchant_order_id"],
        "status": row["status"],
    }


def _parse_time(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%d %H:%M:%S")


def _month_bounds(month: str) -> tuple[str, str]:
    year, mon = (int(part) for part in month.split("-"))
    start = f"{year:04d}-{mon:02d}-01 00:00:00"
    if mon == 12:
        end = f"{year + 1:04d}-01-01 00:00:00"
    else:
        end = f"{year:04d}-{mon + 1:02d}-01 00:00:00"
    return start, end
