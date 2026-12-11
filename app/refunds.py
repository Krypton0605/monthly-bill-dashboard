"""Suggest refund pairs and apply a confirmation. Nothing is hidden before the user confirms."""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta

from app.categorize import is_failed_status, normalize_merchant
from app.db import utc_now

WINDOW = timedelta(days=45)
# A confirmed link with this note ties a return to a refund already deducted from the expense text.
STATED_REFUND_NOTE = "covers_stated_refund"

METHOD_LABELS = {
    "order_id": "交易单号对上了",
    "merchant_order": "商家订单号对上了",
    "merchant_amount_window": "商户、金额和时间接近，只是疑似",
    "merchant_amount_earlier": "45 天内没有对上，更早的同商户同金额付款，只是疑似",
    "inline_column": "账单里写了成功退款，确认后才从支出里扣",
    "status_refund": "账单状态写了退款，确认后才从支出里扣",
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
    start, end = month_bounds(month)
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
    inline_cases = _pending_inline_cases(conn, start, end)
    already_shown = _return_ids_on_cards(cases) | _return_ids_on_cards(inline_cases)
    for row in unmatched:
        if int(row["id"]) in already_shown:
            continue
        cases.append(
            {
                "id": None,
                "kind": "unmatched",
                "status": "pending",
                "method": "",
                "method_label": "还没有对上原单",
                "original": None,
                "refund": _brief(row),
                **_describe_originals(conn, row),
            }
        )
    cases.extend(inline_cases)
    return cases


def _pending_inline_cases(conn: sqlite3.Connection, start: str, end: str) -> list[dict]:
    rejected_originals = {
        int(row["original_tx_id"])
        for row in conn.execute(
            "SELECT original_tx_id FROM refund_links WHERE status = 'rejected'"
        )
    }
    cases = []
    for row in _inline_refund_rows(conn, start, end):
        # Rejecting a suggested pair already said this expense is not that refund.
        if int(row["id"]) in rejected_originals:
            continue
        stated = _stated_refund_cents(row)
        if stated <= 0:
            continue
        # The return already has its own pair card. A second status card would deduct it again.
        if _return_already_on_another_card(conn, row, stated):
            continue
        method = "inline_column" if int(row["refunded_amount_cents"] or 0) > 0 else "status_refund"
        cases.append(
            {
                "id": int(row["id"]),
                "kind": "inline",
                "status": "pending",
                "method": method,
                "method_label": METHOD_LABELS[method],
                "original": _brief(row),
                "refund": None,
                "inline_refund_cents": stated,
                **_describe_returns(conn, row, stated),
            }
        )
    return cases


def _return_ids_on_cards(cases: list[dict]) -> set[int]:
    ids: set[int] = set()
    for case in cases:
        if case.get("refund"):
            ids.add(int(case["refund"]["id"]))
        for row in case.get("refund_returns") or []:
            ids.add(int(row["id"]))
    return ids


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
    stated = _stated_refund_cents(row)
    if _return_already_on_another_card(conn, row, stated):
        raise ReviewError("这笔退回已经在另一张卡片上，不能再扣一次。")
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
    _bind_order_matched_return(conn, row, stated, status, offset)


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
    if _stated_refund_cents(row) <= 0:
        raise ReviewError("这笔账单没有写出成功退款金额。")
    if row["refund_match_status"] in {"confirmed", "partial", "rejected"} or int(row["refund_offset_cents"] or 0) > 0:
        raise ReviewError("这笔退款已经处理过了。")
    return row



def _stated_refund_cents(row: sqlite3.Row) -> int:
    """Refund amount written on the expense itself: 成功退款 column, or WeChat status."""
    stated = int(row["refunded_amount_cents"] or 0)
    if stated > 0:
        return stated
    if row["direction"] != "out":
        return 0
    status = row["status"] or ""
    if "退款" not in status:
        return 0
    if "全额退款" in status:
        return int(row["amount_cents"])
    matched = re.search(r"已退款\s*[（(]?\s*[¥￥]?\s*(\d+(?:\.\d+)?)", status)
    if not matched:
        return 0
    return int(round(float(matched.group(1)) * 100))


def _inline_refund_rows(conn: sqlite3.Connection, start: str, end: str) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT * FROM transactions
        WHERE direction = 'out'
          AND (ifnull(refunded_amount_cents, 0) > 0 OR status LIKE '%退款%')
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
    already = int(original["refund_offset_cents"] or 0)
    additional = offset_cents
    note = ""
    # The expense text and the later return can be the same refund. Deduct it once.
    if int(refund["amount_cents"]) == _stated_refund_credit(conn, original):
        additional = 0
        note = STATED_REFUND_NOTE
    elif _order_matched_status_already_deducted(conn, refund, original):
        additional = 0
        note = STATED_REFUND_NOTE
    total_offset = min(int(original["amount_cents"]), already + additional)
    conn.execute(
        """
        UPDATE refund_links
        SET status = ?, offset_cents = ?, note = ?, updated_at = ?
        WHERE id = ?
        """,
        (status, offset_cents, note, now, int(link["id"])),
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


def _stated_refund_credit(conn: sqlite3.Connection, original: sqlite3.Row) -> int:
    """Refund already deducted from the expense's own text, and not yet tied to a return.

    Pair offsets are stored on refund_links. Anything left over was confirmed from the
    status line or the 成功退款 column. A later return of that same amount is not a second refund.
    """
    stated = _stated_refund_cents(original)
    if stated <= 0:
        return 0
    already = int(original["refund_offset_cents"] or 0)
    if already < stated:
        return 0
    linked = conn.execute(
        """
        SELECT COALESCE(SUM(offset_cents), 0) AS total
        FROM refund_links
        WHERE original_tx_id = ?
          AND status IN ('confirmed', 'partial')
          AND note != ?
        """,
        (int(original["id"]), STATED_REFUND_NOTE),
    ).fetchone()
    credit = already - int(linked["total"] or 0)
    if credit < stated:
        return 0
    consumed = conn.execute(
        """
        SELECT id FROM refund_links
        WHERE original_tx_id = ? AND status IN ('confirmed', 'partial') AND note = ?
        """,
        (int(original["id"]), STATED_REFUND_NOTE),
    ).fetchone()
    if consumed is not None:
        return 0
    return stated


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
    found = _pair_original(conn, refund)
    if found is not None and _open_status_card_claims_return(conn, refund, int(found[0]["id"])):
        # A still-open status refund already matches this return by order number.
        # Pairing it to a different expense would open a second confirmable card.
        return None
    covered = _order_status_already_covered(conn, refund)
    if covered is None or found is None or int(found[0]["id"]) == int(covered["id"]):
        return found
    # The stated refund was confirmed before this return arrived. Link the return to
    # that expense, where the existing credit keeps the second confirmation from deducting.
    if _remaining_cents(covered) > 0:
        return covered, _order_link_method(covered, refund)
    return None


def _pair_original(conn, refund) -> tuple[sqlite3.Row, str] | None:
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
    if rows:
        return _closest(rows, refund), "merchant_amount_window"
    earlier = _earlier_same_merchant_amount(conn, refund, merchant, low, rejected)
    if len(earlier) == 1:
        return earlier[0], "merchant_amount_earlier"
    return None



def _earlier_same_merchant_amount(conn, refund, merchant: str, recent_start: str, rejected: set[int]):
    """Only after the 45-day search finds nothing: same merchant and amount, earlier than that window."""
    rows = _eligible_originals(
        conn.execute(
            """
            SELECT * FROM transactions
            WHERE id != ? AND platform = ? AND direction = 'out'
              AND amount_cents = ?
              AND transacted_at < ?
              AND refund_match_status != 'confirmed'
            """,
            (refund["id"], refund["platform"], refund["amount_cents"], recent_start),
        ).fetchall(),
        rejected,
    )
    return [
        row
        for row in rows
        if normalize_merchant(row["merchant"]) == merchant
        and row["transacted_at"] <= refund["transacted_at"]
    ]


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



def _looks_like_refund_in(row: sqlite3.Row) -> bool:
    if row["direction"] != "in":
        return False
    blob = " ".join(
        str(row[key] or "")
        for key in ("status", "tx_type", "description", "merchant")
    )
    return "退款" in blob


def _merchant_related(left: str | None, right: str | None) -> bool:
    a = normalize_merchant(left)
    b = normalize_merchant(right)
    if not a or not b:
        return False
    if a == b:
        return True
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    return len(shorter) >= 2 and shorter in longer


def _order_keys(row: sqlite3.Row) -> set[str]:
    keys = set()
    for key in ("order_id", "merchant_order_id"):
        value = (row[key] or "").strip()
        if value:
            keys.add(value)
    return keys


def _incoming_refunds(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    rows = conn.execute(
        """
        SELECT * FROM transactions
        WHERE direction = 'in'
        ORDER BY transacted_at, id
        """
    ).fetchall()
    return [row for row in rows if _looks_like_refund_in(row)]


def _linked_refund_ids(conn: sqlite3.Connection) -> set[int]:
    """Returns already shown on a pair card, or already confirmed. Don't list them again."""
    rows = conn.execute(
        """
        SELECT refund_tx_id FROM refund_links
        WHERE status IN ('suspected', 'confirmed', 'partial')
        """
    ).fetchall()
    return {int(row["refund_tx_id"]) for row in rows}


def _same_amount_returns(conn: sqlite3.Connection, original: sqlite3.Row, stated: int) -> list[sqlite3.Row]:
    """Incoming refund rows in the match window whose amount equals the stated refund."""
    start = _parse_time(original["transacted_at"])
    end = start + WINDOW
    found = []
    for row in _incoming_refunds(conn):
        if row["platform"] != original["platform"]:
            continue
        when = _parse_time(row["transacted_at"])
        if when < start or when > end:
            continue
        if int(row["amount_cents"]) != stated:
            continue
        found.append(row)
    return found


def _return_already_on_another_card(conn: sqlite3.Connection, original: sqlite3.Row, stated: int) -> bool:
    """True when every return this status line would claim already has a pair card."""
    rows = _same_amount_returns(conn, original, stated)
    if not rows:
        return False
    return all(_blocking_link(conn, int(row["id"])) for row in rows)


def _open_status_card_claims_return(conn, refund, paired_original_id: int) -> bool:
    """An unresolved status refund shares this return's order number, and the pair does not."""
    keys = _order_keys(refund)
    if not keys:
        return False
    rejected = _rejected_originals(conn, int(refund["id"]))
    rows = conn.execute(
        """
        SELECT * FROM transactions
        WHERE direction = 'out' AND platform = ?
          AND ifnull(refund_offset_cents, 0) = 0
          AND refund_match_status NOT IN ('confirmed', 'partial', 'rejected')
          AND id NOT IN (
            SELECT original_tx_id FROM refund_links
            WHERE status IN ('suspected', 'confirmed', 'partial')
          )
        """,
        (refund["platform"],),
    ).fetchall()
    owners = [
        row
        for row in _eligible_originals(rows, rejected)
        if _order_keys(row) & keys and _stated_refund_cents(row) == int(refund["amount_cents"])
    ]
    if not owners:
        return False
    return all(int(row["id"]) != paired_original_id for row in owners)


def _bind_order_matched_return(conn, original: sqlite3.Row, stated: int, status: str, deducted: int) -> None:
    """Remember the one return whose order number matches a status refund just confirmed.

    Without this link, the same return can later pair to a different expense and be deducted again.
    """
    matches = [
        row
        for row in _same_amount_returns(conn, original, stated)
        if _order_keys(original) & _order_keys(row) and not _blocking_link(conn, int(row["id"]))
    ]
    if len(matches) != 1:
        return
    refund = matches[0]
    existing = conn.execute(
        "SELECT id FROM refund_links WHERE original_tx_id = ? AND refund_tx_id = ?",
        (int(original["id"]), int(refund["id"])),
    ).fetchone()
    if existing is not None:
        return
    now = utc_now()
    overlap = _order_keys(original) & _order_keys(refund)
    merchant_order = (original["merchant_order_id"] or "").strip()
    method = "merchant_order" if merchant_order and merchant_order in overlap else "order_id"
    conn.execute(
        """
        INSERT INTO refund_links (
            original_tx_id, refund_tx_id, status, method, offset_cents, note, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (int(original["id"]), int(refund["id"]), status, method, deducted, STATED_REFUND_NOTE, now, now),
    )
    conn.execute(
        """
        UPDATE transactions
        SET refund_match_status = ?, refund_match_tx_id = ?, refund_candidate = 1,
            refund_match_method = ?, updated_at = ?
        WHERE id = ?
        """,
        (status, int(original["id"]), method, now, int(refund["id"])),
    )
    conn.execute(
        """
        UPDATE transactions
        SET refund_match_tx_id = ?, updated_at = ?
        WHERE id = ?
        """,
        (int(refund["id"]), now, int(original["id"])),
    )


def _order_link_method(original: sqlite3.Row, refund) -> str:
    overlap = _order_keys(original) & _order_keys(refund)
    merchant_order = (original["merchant_order_id"] or "").strip()
    if merchant_order and merchant_order in overlap:
        return "merchant_order"
    return "order_id"


def _order_status_already_covered(conn, refund) -> sqlite3.Row | None:
    """Expense whose order-matched status refund of this amount is already deducted, and not yet tied to a return."""
    keys = _order_keys(refund)
    if not keys:
        return None
    amount = int(refund["amount_cents"])
    rejected = _rejected_originals(conn, int(refund["id"]))
    rows = conn.execute(
        """
        SELECT * FROM transactions
        WHERE direction = 'out' AND platform = ?
          AND ifnull(refund_offset_cents, 0) > 0
        """,
        (refund["platform"],),
    ).fetchall()
    covered = [
        row
        for row in rows
        if int(row["id"]) not in rejected
        and _order_keys(row) & keys
        and _stated_refund_cents(row) == amount
        and _stated_refund_credit(conn, row) == amount
    ]
    if not covered:
        return None
    return _closest(covered, refund)


def _order_matched_status_already_deducted(conn, refund, original) -> bool:
    """A different expense already deducted this order-matched status refund."""
    keys = _order_keys(refund)
    if not keys:
        return False
    amount = int(refund["amount_cents"])
    rows = conn.execute(
        """
        SELECT * FROM transactions
        WHERE direction = 'out' AND platform = ? AND id != ?
          AND ifnull(refund_offset_cents, 0) > 0
        """,
        (refund["platform"], int(original["id"])),
    ).fetchall()
    for row in rows:
        if not (_order_keys(row) & keys) or _stated_refund_cents(row) != amount:
            continue
        if _stated_refund_credit(conn, row) == amount:
            return True
        taken = conn.execute(
            """
            SELECT id FROM refund_links
            WHERE original_tx_id = ? AND status IN ('confirmed', 'partial') AND note = ?
            """,
            (int(row["id"]), STATED_REFUND_NOTE),
        ).fetchone()
        if taken is not None:
            return True
    return False


def _describe_returns(conn: sqlite3.Connection, original: sqlite3.Row, stated: int) -> dict:
    """Find the incoming refund rows that may have returned this expense."""
    start = _parse_time(original["transacted_at"])
    end = start + WINDOW
    linked = _linked_refund_ids(conn)
    order_hits = []
    merchant_hits = []
    amount_hits = []
    for row in _incoming_refunds(conn):
        if int(row["id"]) in linked:
            continue
        if row["platform"] != original["platform"]:
            continue
        when = _parse_time(row["transacted_at"])
        if when < start or when > end:
            continue
        if int(row["amount_cents"]) != stated:
            continue
        if _order_keys(original) & _order_keys(row):
            order_hits.append(row)
        elif _merchant_related(original["merchant"], row["merchant"]):
            merchant_hits.append(row)
        else:
            amount_hits.append(row)

    if len(order_hits) == 1:
        return {
            "refund_returns": [_brief(order_hits[0])],
            "refund_return_note": "订单号对上了这笔退回。",
            "refund_return_unclear": False,
        }
    if len(order_hits) > 1:
        return {
            "refund_returns": [_brief(row) for row in order_hits],
            "refund_return_note": "分不清是哪一笔退回：有多笔订单号能对上。",
            "refund_return_unclear": True,
        }

    related = merchant_hits
    if len(related) == 1:
        rivals = _competing_originals(conn, original, related[0], stated)
        if rivals:
            return {
                "refund_returns": [_brief(related[0])],
                "refund_return_note": "分不清是哪一笔退回：这笔退回也可能对应别的原支出。",
                "refund_return_unclear": True,
            }
        return {
            "refund_returns": [_brief(related[0])],
            "refund_return_note": "账单未标注对应关系，这是按商户和金额推测的。",
            "refund_return_unclear": False,
        }
    if len(related) > 1:
        return {
            "refund_returns": [_brief(row) for row in related],
            "refund_return_note": "分不清是哪一笔退回：同一商户有多笔金额相同的退回。",
            "refund_return_unclear": True,
        }
    if amount_hits:
        return {
            "refund_returns": [_brief(row) for row in amount_hits],
            "refund_return_note": "分不清是哪一笔退回：只找到金额相同、商户对不上的退回。",
            "refund_return_unclear": True,
        }
    return {
        "refund_returns": [],
        "refund_return_note": "没有找到单独的退回流水。退款只写在原支出的账单状态里。",
        "refund_return_unclear": True,
    }


def _competing_originals(conn, original, refund, stated: int) -> list[sqlite3.Row]:
    rows = conn.execute(
        """
        SELECT * FROM transactions
        WHERE direction = 'out' AND platform = ? AND id != ?
          AND transacted_at <= ?
        """,
        (original["platform"], int(original["id"]), refund["transacted_at"]),
    ).fetchall()
    rivals = []
    for row in rows:
        if not _merchant_related(row["merchant"], refund["merchant"]):
            continue
        if _stated_refund_cents(row) == stated or int(row["amount_cents"]) == stated:
            if row["refund_match_status"] in {"confirmed", "partial"}:
                continue
            rivals.append(row)
    return rivals


def _describe_originals(conn: sqlite3.Connection, refund: sqlite3.Row) -> dict:
    """For a refund that has no paired original, list possible original expenses."""
    when = _parse_time(refund["transacted_at"])
    low = (when - WINDOW).strftime("%Y-%m-%d %H:%M:%S")
    rejected = _rejected_originals(conn, int(refund["id"]))
    rows = conn.execute(
        """
        SELECT * FROM transactions
        WHERE direction = 'out' AND platform = ?
          AND transacted_at >= ? AND transacted_at <= ?
        """,
        (refund["platform"], low, refund["transacted_at"]),
    ).fetchall()
    order_hits = []
    merchant_hits = []
    for row in rows:
        if int(row["id"]) in rejected or is_failed_status(row["status"]):
            continue
        if _order_keys(row) & _order_keys(refund):
            order_hits.append(row)
        elif _merchant_related(row["merchant"], refund["merchant"]) and (
            int(row["amount_cents"]) == int(refund["amount_cents"])
            or _stated_refund_cents(row) == int(refund["amount_cents"])
        ):
            merchant_hits.append(row)
    if len(order_hits) == 1:
        return {
            "original_candidates": [_brief(order_hits[0])],
            "original_note": "订单号对上了这笔原支出。",
            "original_unclear": False,
        }
    if len(order_hits) > 1:
        return {
            "original_candidates": [_brief(row) for row in order_hits],
            "original_note": "分不清是哪一笔原支出：有多笔订单号能对上。",
            "original_unclear": True,
        }
    if len(merchant_hits) == 1:
        return {
            "original_candidates": [_brief(merchant_hits[0])],
            "original_note": "账单未标注对应关系，这是按商户和金额推测的。",
            "original_unclear": False,
        }
    if len(merchant_hits) > 1:
        return {
            "original_candidates": [_brief(row) for row in merchant_hits],
            "original_note": "分不清是哪一笔原支出：同一商户有多笔金额接近的支出。",
            "original_unclear": True,
        }
    merchant = normalize_merchant(refund["merchant"])
    earlier = []
    if merchant:
        earlier = _earlier_same_merchant_amount(conn, refund, merchant, low, rejected)
    if len(earlier) == 1:
        return {
            "original_candidates": [_brief(earlier[0])],
            "original_note": "账单未标注对应关系，这是按商户和金额推测的。原支出在 45 天以前。",
            "original_unclear": False,
        }
    if len(earlier) > 1:
        return {
            "original_candidates": [_brief(row) for row in earlier],
            "original_note": "分不清是哪一笔原支出：45 天以前有多笔同商户、同金额的付款。",
            "original_unclear": True,
        }
    return {
        "original_candidates": [],
        "original_note": "分不清原支出是哪一笔：没有找到能对上的付款。",
        "original_unclear": True,
    }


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


def month_bounds(month: str) -> tuple[str, str]:
    year, mon = (int(part) for part in month.split("-"))
    start = f"{year:04d}-{mon:02d}-01 00:00:00"
    if mon == 12:
        end = f"{year + 1:04d}-01-01 00:00:00"
    else:
        end = f"{year:04d}-{mon + 1:02d}-01 00:00:00"
    return start, end
