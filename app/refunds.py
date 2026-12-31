"""Refund review: suggest pairs, confirm before deducting, deduct each refund once."""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta

from app.categorize import is_failed_status, normalize_merchant
from app.db import utc_now

WINDOW = timedelta(days=45)
# Transfer refunds are nameless or misnamed, so the merchant window is too wide.
# WeChat reverse transfers land in the same minute; 15 minutes covers clock skew
# and a short posting delay, and still excludes same-day AA receipts hours apart.
TRANSFER_WINDOW = timedelta(minutes=15)
# Return may precede the original by at most this clock skew.
TRANSFER_CLOCK_SKEW = timedelta(minutes=2)
TRANSFER_SCORE_THRESHOLD = 75
TRANSFER_METHOD = "transfer_amount_time_remark"
TRANSFER_WEIGHTS = {
    "same_minute": 40,
    "within_5_minutes": 30,
    "within_15_minutes": 20,
    "remark_equal": 40,
    "remark_one_empty": 15,
    "remark_both_empty": 10,
    "transfer_type": 20,
}
STATED_REFUND_NOTE = "covers_stated_refund"
ACTIVE = "('suspected', 'confirmed', 'partial')"
METHOD_LABELS = {
    "order_id": "交易单号对上了",
    "merchant_order": "商家订单号对上了",
    "merchant_amount_window": "商户、金额和时间接近，只是疑似",
    "merchant_amount_earlier": "45 天内没有对上，更早的同商户同金额付款，只是疑似",
    "inline_column": "账单里写了成功退款，确认后才从支出里扣",
    "status_refund": "账单状态写了退款，确认后才从支出里扣",
    TRANSFER_METHOD: "金额、时间和备注接近，只是疑似转账退回",
}


class ReviewError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def order_keys(row: sqlite3.Row) -> set[str]:
    return {v for v in ((row["order_id"] or "").strip(), (row["merchant_order_id"] or "").strip()) if v}


def stated_cents(row: sqlite3.Row) -> int:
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
    m = re.search(r"已退款\s*[（(]?\s*[¥￥]?\s*(\d+(?:\.\d+)?)", status)
    return int(round(float(m.group(1)) * 100)) if m else 0


def remaining(row: sqlite3.Row) -> int:
    return max(0, int(row["amount_cents"]) - int(row["refund_offset_cents"] or 0))


class Once:
    """Claims on a return: settled absorptions, or still-open status cards.

    Same refund only via same-expense stated credit, or a shared order number.
    No shared order ⇒ OPEN-1 may deduct again. Pairing / cards / confirm ask here;
    only confirm helpers write offsets and links.
    """

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def unused_credit(self, expense: sqlite3.Row) -> int:
        need, have = stated_cents(expense), int(expense["refund_offset_cents"] or 0)
        if need <= 0 or have < need:
            return 0
        real = self.conn.execute(
            """
            SELECT COALESCE(SUM(offset_cents), 0) AS total FROM refund_links
            WHERE original_tx_id = ? AND status IN ('confirmed', 'partial') AND note != ?
            """,
            (int(expense["id"]), STATED_REFUND_NOTE),
        ).fetchone()
        if have - int(real["total"] or 0) < need:
            return 0
        return 0 if self._note_link(int(expense["id"])) else need

    def _note_link(self, expense_id: int):
        return self.conn.execute(
            """
            SELECT id FROM refund_links
            WHERE original_tx_id = ? AND status IN ('confirmed', 'partial') AND note = ?
            """,
            (expense_id, STATED_REFUND_NOTE),
        ).fetchone()

    def _same_order_amount(self, refund, rows) -> list[sqlite3.Row]:
        keys = order_keys(refund)
        if not keys:
            return []
        amount = int(refund["amount_cents"])
        return [row for row in rows if order_keys(row) & keys and stated_cents(row) == amount]

    def absorptions(self, refund) -> list[tuple[sqlite3.Row, bool]]:
        """Settled: expenses that already deducted this return via shared order + stated amount."""
        rows = self.conn.execute(
            """
            SELECT * FROM transactions
            WHERE deleted = 0 AND direction = 'out' AND platform = ? AND ifnull(refund_offset_cents, 0) > 0
            """,
            (refund["platform"],),
        ).fetchall()
        amount = int(refund["amount_cents"])
        out = []
        for row in self._same_order_amount(refund, rows):
            open_credit = self.unused_credit(row) == amount
            if open_credit or self._note_link(int(row["id"])):
                out.append((row, open_credit))
        return out

    def open_claimants(self, refund) -> list[sqlite3.Row]:
        """Pending: unconfirmed status cards that claim this return by shared order + amount."""
        rejected = rejected_originals(self.conn, int(refund["id"]))
        rows = self.conn.execute(
            f"""
            SELECT * FROM transactions
            WHERE deleted = 0 AND direction = 'out' AND platform = ?
              AND ifnull(refund_offset_cents, 0) = 0
              AND refund_match_status NOT IN ('confirmed', 'partial', 'rejected')
              AND id NOT IN (SELECT original_tx_id FROM refund_links WHERE status IN {ACTIVE})
            """,
            (refund["platform"],),
        ).fetchall()
        return self._same_order_amount(refund, keep_originals(rows, rejected))

    def deduct_cents(self, refund, expense: sqlite3.Row, asked: int) -> tuple[int, str]:
        amount = int(refund["amount_cents"])
        if amount == self.unused_credit(expense):
            return 0, STATED_REFUND_NOTE
        for row, _ in self.absorptions(refund):
            if int(row["id"]) != int(expense["id"]):
                return 0, STATED_REFUND_NOTE
        return asked, ""

    def rematch_target(self, refund) -> sqlite3.Row | None:
        rejected = rejected_originals(self.conn, int(refund["id"]))
        opens = [row for row, open_credit in self.absorptions(refund) if open_credit and int(row["id"]) not in rejected]
        return closest(opens, refund) if opens else None

    def blocks_other_pair(self, refund, paired_id: int) -> bool:
        owners = self.open_claimants(refund)
        return bool(owners) and all(int(r["id"]) != paired_id for r in owners)

    def window_returns(
        self, expense: sqlite3.Row, stated: int, *, shared_order: bool = False, unbound_only: bool = False
    ) -> list[sqlite3.Row]:
        """Same-amount returns near this expense; optional shared-order / still-unbound filters."""
        keys = order_keys(expense) if shared_order else None
        out = []
        for row in returns_in_window(self.conn, expense, stated):
            if keys is not None and not (keys & order_keys(row)):
                continue
            if unbound_only and has_active_link(self.conn, int(row["id"])):
                continue
            out.append(row)
        return out

    def returns_already_paired(self, expense: sqlite3.Row, stated: int) -> bool:
        rows = self.window_returns(expense, stated)
        return bool(rows) and all(has_active_link(self.conn, int(r["id"])) for r in rows)


def match_pending(conn: sqlite3.Connection) -> int:
    created, once = 0, Once(conn)
    for refund in conn.execute(
        "SELECT * FROM transactions WHERE deleted = 0 AND direction = 'in' AND refund_candidate = 1 ORDER BY transacted_at, id"
    ):
        if has_active_link(conn, int(refund["id"])):
            continue
        found = choose_original(conn, once, refund)
        if not found:
            continue
        original, method = found
        now = utc_now()
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO refund_links (
                original_tx_id, refund_tx_id, status, method, offset_cents, note, created_at, updated_at
            ) VALUES (?, ?, 'suspected', ?, NULL, '', ?, ?)
            """,
            (int(original["id"]), int(refund["id"]), method, now, now),
        )
        if cur.rowcount:
            created += 1
        mark_pair(conn, int(original["id"]), int(refund["id"]), method, now)
    return created


def list_cases(conn: sqlite3.Connection, month: str) -> list[dict]:
    start, end = month_bounds(month)
    once, cases = Once(conn), []
    for link in conn.execute(
        """
        SELECT link.* FROM refund_links AS link
        JOIN transactions AS o ON o.id = link.original_tx_id
        JOIN transactions AS r ON r.id = link.refund_tx_id
        WHERE link.status = 'suspected'
          AND o.deleted = 0 AND r.deleted = 0
          AND ((o.transacted_at >= ? AND o.transacted_at < ?)
            OR (r.transacted_at >= ? AND r.transacted_at < ?))
        ORDER BY r.transacted_at, link.id
        """,
        (start, end, start, end),
    ):
        cases.append(
            card(
                "pair",
                link["method"],
                tx(conn, link["original_tx_id"]),
                tx(conn, link["refund_tx_id"]),
                link_id=int(link["id"]),
                status=link["status"],
            )
        )
    inline = inline_cases(conn, once, start, end)
    shown = ids_on_cards(cases) | ids_on_cards(inline)
    for row in conn.execute(
        f"""
        SELECT * FROM transactions
        WHERE deleted = 0 AND direction = 'in' AND refund_candidate = 1
          AND transacted_at >= ? AND transacted_at < ?
          AND id NOT IN (SELECT refund_tx_id FROM refund_links WHERE status IN {ACTIVE})
        ORDER BY transacted_at, id
        """,
        (start, end),
    ):
        if int(row["id"]) in shown:
            continue
        item = card("unmatched", "", None, row, link_id=None, status="pending")
        item["method_label"] = "还没有对上原单"
        item.update(guess_originals(conn, row))
        cases.append(item)
    cases.extend(inline)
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
    link, original, refund = load_link(conn, link_id)
    require_suspected(link)
    left = remaining(original)
    if left <= 0:
        raise ReviewError("这笔原支出已经全额抵消过了。")
    if int(refund["amount_cents"]) < left:
        raise ReviewError("退回的金额小于原支出，请改用部分退款并填写金额。")
    apply_return(conn, link, original, refund, left, "confirmed")


def confirm_partial(conn: sqlite3.Connection, link_id: int, offset_cents: int) -> None:
    link, original, refund = load_link(conn, link_id)
    require_suspected(link)
    if offset_cents <= 0:
        raise ReviewError("部分退款金额要大于 0。")
    if offset_cents > int(refund["amount_cents"]):
        raise ReviewError("部分退款不能超过这笔退回的金额。")
    left = remaining(original)
    if left <= 0:
        raise ReviewError("这笔原支出已经全额抵消过了。")
    if offset_cents > left:
        raise ReviewError(
            "部分退款不能超过剩余可抵消的支出。"
            if int(original["refund_offset_cents"] or 0) > 0
            else "部分退款不能超过原来的支出。"
        )
    apply_return(conn, link, original, refund, offset_cents, "confirmed" if offset_cents == left else "partial")


def confirm_inline(conn: sqlite3.Connection, tx_id: int) -> None:
    row = load_inline(conn, tx_id)
    stated = stated_cents(row)
    if Once(conn).returns_already_paired(row, stated):
        raise ReviewError("这笔退回已经在另一张卡片上，不能再扣一次。")
    left = remaining(row)
    if left <= 0:
        raise ReviewError("这笔原支出已经全额抵消过了。")
    offset = min(stated, left)
    status = "confirmed" if offset >= int(row["amount_cents"]) else "partial"
    now = utc_now()
    set_expense_offset(conn, row, int(row["refund_offset_cents"] or 0) + offset, status, "inline_column", now)
    tie_order_return(conn, row, stated, status, offset, now)
    tie_confirmed_return(conn, row, stated, status, offset, now)


def dismiss_inline(conn: sqlite3.Connection, tx_id: int) -> None:
    row = load_inline(conn, tx_id)
    mark_rejected(conn, int(row["id"]), utc_now(), drop_candidate=True, clear_match=False, method="inline_column")


def dismiss_unmatched(conn: sqlite3.Connection, tx_id: int) -> None:
    row = tx(conn, tx_id)
    if row is None:
        raise ReviewError("没有找到这笔退款流水。")
    if row["direction"] != "in" or not row["refund_candidate"]:
        raise ReviewError("这笔流水当前不在退款待审核队列里。")
    if has_active_link(conn, tx_id):
        raise ReviewError("这笔退款已经有配对记录，请先处理对应卡片。")
    mark_rejected(conn, tx_id, utc_now(), drop_candidate=True)


def reject_link(conn: sqlite3.Connection, link_id: int) -> None:
    link, original, refund = load_link(conn, link_id)
    require_suspected(link)
    now = utc_now()
    conn.execute("UPDATE refund_links SET status = 'rejected', updated_at = ? WHERE id = ?", (now, link_id))
    for tx_id in (int(original["id"]), int(refund["id"])):
        still = conn.execute(
            """
            SELECT id FROM refund_links
            WHERE status = 'suspected' AND id != ? AND (original_tx_id = ? OR refund_tx_id = ?)
            """,
            (link_id, tx_id, tx_id),
        ).fetchone()
        if still is None:
            mark_rejected(conn, tx_id, now)


def month_bounds(month: str) -> tuple[str, str]:
    year, mon = (int(p) for p in month.split("-"))
    start = f"{year:04d}-{mon:02d}-01 00:00:00"
    end = f"{year + 1:04d}-01-01 00:00:00" if mon == 12 else f"{year:04d}-{mon + 1:02d}-01 00:00:00"
    return start, end


def choose_original(conn, once: Once, refund) -> tuple[sqlite3.Row, str] | None:
    found = suggest_original(conn, refund)
    if found and once.blocks_other_pair(refund, int(found[0]["id"])):
        return None
    owner = once.rematch_target(refund)
    if owner is None or found is None or int(found[0]["id"]) == int(owner["id"]):
        return found
    return (owner, link_method(owner, refund)) if remaining(owner) > 0 else None


def suggest_original(conn, refund) -> tuple[sqlite3.Row, str] | None:
    rejected = rejected_originals(conn, int(refund["id"]))
    mo, oid = (refund["merchant_order_id"] or "").strip(), (refund["order_id"] or "").strip()
    if mo:
        rows = outs(conn, refund, rejected, "merchant_order_id = ?", (mo,))
        if rows:
            return closest(rows, refund), "merchant_order"
    if oid:
        rows = outs(conn, refund, rejected, "(order_id = ? OR merchant_order_id = ?)", (oid, oid))
        if rows:
            return closest(rows, refund), "order_id"
    merchant = normalize_merchant(refund["merchant"])
    if merchant:
        when = parse_time(refund["transacted_at"])
        low = (when - WINDOW).strftime("%Y-%m-%d %H:%M:%S")
        high = (when + timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
        near = [
            row
            for row in outs(
                conn,
                refund,
                rejected,
                "amount_cents = ? AND transacted_at >= ? AND transacted_at <= ?",
                (refund["amount_cents"], low, high),
            )
            if normalize_merchant(row["merchant"]) == merchant
        ]
        if near:
            return closest(near, refund), "merchant_amount_window"
        earlier = earlier_unique(conn, refund, merchant, low, rejected)
        if len(earlier) == 1:
            return earlier[0], "merchant_amount_earlier"
    # Empty or unmatched names: only a unique transfer-style candidate, never auto-confirm.
    found = unique_transfer_original(conn, refund, rejected)
    return (found, TRANSFER_METHOD) if found is not None else None


def apply_return(conn, link, original, refund, offset_cents: int, status: str) -> None:
    now = utc_now()
    add, note = Once(conn).deduct_cents(refund, original, offset_cents)
    total = min(int(original["amount_cents"]), int(original["refund_offset_cents"] or 0) + add)
    conn.execute(
        "UPDATE refund_links SET status = ?, offset_cents = ?, note = ?, updated_at = ? WHERE id = ?",
        (status, offset_cents, note, now, int(link["id"])),
    )
    set_expense_offset(conn, original, total, status, link["method"], now, match_id=int(refund["id"]))
    set_return_side(conn, refund, original, status, link["method"], now)


def tie_order_return(conn, original: sqlite3.Row, stated: int, status: str, deducted: int, now: str) -> None:
    """After status confirm: bind the one already-imported same-order return (covers note, no second deduct)."""
    matches = Once(conn).window_returns(original, stated, shared_order=True, unbound_only=True)
    if len(matches) != 1:
        return
    refund = matches[0]
    if conn.execute(
        "SELECT id FROM refund_links WHERE original_tx_id = ? AND refund_tx_id = ?",
        (int(original["id"]), int(refund["id"])),
    ).fetchone():
        return
    method = link_method(original, refund)
    conn.execute(
        """
        INSERT INTO refund_links (
            original_tx_id, refund_tx_id, status, method, offset_cents, note, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (int(original["id"]), int(refund["id"]), status, method, deducted, STATED_REFUND_NOTE, now, now),
    )
    set_return_side(conn, refund, original, status, method, now)
    conn.execute(
        "UPDATE transactions SET refund_match_tx_id = ?, updated_at = ? WHERE id = ?",
        (int(refund["id"]), now, int(original["id"])),
    )


def tie_confirmed_return(conn, original: sqlite3.Row, stated: int, status: str, deducted: int, now: str) -> None:
    """After inline confirm: bind the unique already-imported return the card pointed at.

    Shared-order binding stays in tie_order_return. Merchant-only guesses never share
    an order number, so without this step the return reappears as unmatched.
    Binding uses covers_stated_refund and does not deduct a second time.
    """
    original = tx(conn, int(original["id"]))
    if original is None:
        return
    if original["refund_match_tx_id"]:
        linked = tx(conn, int(original["refund_match_tx_id"]))
        if linked is not None and has_active_link(conn, int(linked["id"])):
            return
    refund, method = unique_return_for_confirm(conn, original, stated)
    if refund is None:
        return
    if conn.execute(
        "SELECT id FROM refund_links WHERE original_tx_id = ? AND refund_tx_id = ?",
        (int(original["id"]), int(refund["id"])),
    ).fetchone():
        return
    conn.execute(
        """
        INSERT INTO refund_links (
            original_tx_id, refund_tx_id, status, method, offset_cents, note, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (int(original["id"]), int(refund["id"]), status, method, deducted, STATED_REFUND_NOTE, now, now),
    )
    set_return_side(conn, refund, original, status, method, now)
    conn.execute(
        "UPDATE transactions SET refund_match_tx_id = ?, refund_updated_at = ?, updated_at = ? WHERE id = ?",
        (int(refund["id"]), now, now, int(original["id"])),
    )


def unique_return_for_confirm(conn, original: sqlite3.Row, stated: int) -> tuple[sqlite3.Row | None, str]:
    """Pick one unbound return that uniquely belongs to this just-confirmed expense."""
    guess = guess_returns(conn, original, stated)
    rows = []
    for brief_row in guess.get("refund_returns") or []:
        row = tx(conn, int(brief_row["id"]))
        if row is not None and not has_active_link(conn, int(row["id"])):
            rows.append(row)
    if len(rows) != 1:
        return None, ""
    refund = rows[0]
    if order_keys(original) & order_keys(refund):
        return refund, link_method(original, refund)
    if merchants_close(original["merchant"], refund["merchant"]) and not rival_originals(conn, original, refund, stated):
        return refund, "merchant_amount_window"
    if transfer_score(original, refund) >= TRANSFER_SCORE_THRESHOLD:
        others = [
            row
            for row in transfer_originals(conn, refund, rejected_originals(conn, int(refund["id"])))
            if int(row["id"]) != int(original["id"])
        ]
        if not others:
            return refund, TRANSFER_METHOD
    return None, ""


def inline_cases(conn, once: Once, start: str, end: str) -> list[dict]:
    rejected = {
        int(r["original_tx_id"])
        for r in conn.execute("SELECT original_tx_id FROM refund_links WHERE status = 'rejected'")
    }
    out = []
    for row in conn.execute(
        f"""
        SELECT * FROM transactions
        WHERE deleted = 0 AND direction = 'out'
          AND (ifnull(refunded_amount_cents, 0) > 0 OR status LIKE '%退款%')
          AND ifnull(refund_offset_cents, 0) = 0
          AND refund_match_status NOT IN ('confirmed', 'partial', 'rejected')
          AND transacted_at >= ? AND transacted_at < ?
          AND id NOT IN (SELECT original_tx_id FROM refund_links WHERE status IN {ACTIVE})
        ORDER BY transacted_at, id
        """,
        (start, end),
    ):
        if int(row["id"]) in rejected:
            continue
        stated = stated_cents(row)
        if stated <= 0 or once.returns_already_paired(row, stated):
            continue
        method = "inline_column" if int(row["refunded_amount_cents"] or 0) > 0 else "status_refund"
        item = card("inline", method, row, None, link_id=int(row["id"]), status="pending")
        item["inline_refund_cents"] = stated
        item.update(guess_returns(conn, row, stated))
        out.append(item)
    return out


def guess_returns(conn, original: sqlite3.Row, stated: int) -> dict:
    start = parse_time(original["transacted_at"])
    end, linked = start + WINDOW, linked_refund_ids(conn)
    by_order, by_merchant, by_amount = [], [], []
    for row in income_refunds(conn):
        if int(row["id"]) in linked or row["platform"] != original["platform"]:
            continue
        when = parse_time(row["transacted_at"])
        if when < start or when > end or int(row["amount_cents"]) != stated:
            continue
        if order_keys(original) & order_keys(row):
            by_order.append(row)
        elif merchants_close(original["merchant"], row["merchant"]):
            by_merchant.append(row)
        else:
            by_amount.append(row)
    hit = pick(by_order, "订单号对上了这笔退回。", "分不清是哪一笔退回：有多笔订单号能对上。", "refund")
    if hit:
        return hit
    if len(by_merchant) == 1:
        unclear = bool(rival_originals(conn, original, by_merchant[0], stated))
        return note_returns(
            [by_merchant[0]],
            "分不清是哪一笔退回：这笔退回也可能对应别的原支出。"
            if unclear
            else "账单未标注对应关系，这是按商户和金额推测的。",
            unclear,
        )
    if len(by_merchant) > 1:
        return note_returns(by_merchant, "分不清是哪一笔退回：同一商户有多笔金额相同的退回。", True)
    if by_amount:
        return note_returns(by_amount, "分不清是哪一笔退回：只找到金额相同、商户对不上的退回。", True)
    return note_returns([], "没有找到单独的退回流水。退款只写在原支出的账单状态里。", True)


def guess_originals(conn, refund: sqlite3.Row) -> dict:
    when = parse_time(refund["transacted_at"])
    low = (when - WINDOW).strftime("%Y-%m-%d %H:%M:%S")
    rejected = rejected_originals(conn, int(refund["id"]))
    by_order, by_merchant = [], []
    for row in conn.execute(
        """
        SELECT * FROM transactions
        WHERE deleted = 0 AND direction = 'out' AND platform = ? AND transacted_at >= ? AND transacted_at <= ?
        """,
        (refund["platform"], low, refund["transacted_at"]),
    ):
        if int(row["id"]) in rejected or is_failed_status(row["status"]):
            continue
        if order_keys(row) & order_keys(refund):
            by_order.append(row)
        elif merchants_close(row["merchant"], refund["merchant"]) and (
            int(row["amount_cents"]) == int(refund["amount_cents"]) or stated_cents(row) == int(refund["amount_cents"])
        ):
            by_merchant.append(row)
    for rows, one, many in (
        (by_order, "订单号对上了这笔原支出。", "分不清是哪一笔原支出：有多笔订单号能对上。"),
        (by_merchant, "账单未标注对应关系，这是按商户和金额推测的。", "分不清是哪一笔原支出：同一商户有多笔金额接近的支出。"),
    ):
        hit = pick(rows, one, many, "original")
        if hit:
            return hit
    merchant = normalize_merchant(refund["merchant"])
    earlier = earlier_unique(conn, refund, merchant, low, rejected) if merchant else []
    hit = pick(
        earlier,
        "账单未标注对应关系，这是按商户和金额推测的。原支出在 45 天以前。",
        "分不清是哪一笔原支出：45 天以前有多笔同商户、同金额的付款。",
        "original",
    )
    if hit:
        return hit
    transfers = transfer_originals(conn, refund, rejected)
    if len(transfers) == 1:
        return note_originals(
            transfers,
            "对方为空或名字对不上。金额、时间和备注接近，只是疑似转账退回，确认前不会抵消。",
            False,
        )
    if len(transfers) > 1:
        return note_originals(
            transfers,
            "分不清是哪一笔原支出：有多笔金额、时间和备注都接近的转账，没有预选。",
            True,
        )
    return note_originals([], "分不清原支出是哪一笔：没有找到能对上的付款。", True)


def pick(rows, one: str, many: str, kind: str) -> dict | None:
    if len(rows) == 1:
        return note_returns([rows[0]], one, False) if kind == "refund" else note_originals([rows[0]], one, False)
    if len(rows) > 1:
        return note_returns(rows, many, True) if kind == "refund" else note_originals(rows, many, True)
    return None


def note_returns(rows, text: str, unclear: bool) -> dict:
    return {"refund_returns": [brief(r) for r in rows], "refund_return_note": text, "refund_return_unclear": unclear}


def note_originals(rows, text: str, unclear: bool) -> dict:
    return {"original_candidates": [brief(r) for r in rows], "original_note": text, "original_unclear": unclear}


def rival_originals(conn, original, refund, stated: int) -> list[sqlite3.Row]:
    return [
        row
        for row in conn.execute(
            """
            SELECT * FROM transactions
            WHERE deleted = 0 AND direction = 'out' AND platform = ? AND id != ? AND transacted_at <= ?
            """,
            (original["platform"], int(original["id"]), refund["transacted_at"]),
        )
        if merchants_close(row["merchant"], refund["merchant"])
        and (stated_cents(row) == stated or int(row["amount_cents"]) == stated)
        and row["refund_match_status"] not in {"confirmed", "partial"}
    ]


def card(kind: str, method: str, original, refund, *, link_id, status: str) -> dict:
    return {
        "id": link_id,
        "kind": kind,
        "status": status,
        "method": method,
        "method_label": METHOD_LABELS.get(method, method),
        "original": brief(original),
        "refund": brief(refund),
    }


def brief(row: sqlite3.Row | None) -> dict | None:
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
        "remaining_cents": remaining(row),
        "direction": row["direction"],
        "order_id": row["order_id"],
        "merchant_order_id": row["merchant_order_id"],
        "status": row["status"],
    }


def tx(conn, tx_id: int):
    return conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()


def require_suspected(link) -> None:
    if link["status"] != "suspected":
        raise ReviewError("这笔退款已经处理过了。")


def load_inline(conn, tx_id: int) -> sqlite3.Row:
    row = tx(conn, tx_id)
    if row is None or row["direction"] != "out":
        raise ReviewError("没有找到这笔带退款金额的支出。")
    if stated_cents(row) <= 0:
        raise ReviewError("这笔账单没有写出成功退款金额。")
    if row["refund_match_status"] in {"confirmed", "partial", "rejected"} or int(row["refund_offset_cents"] or 0) > 0:
        raise ReviewError("这笔退款已经处理过了。")
    return row


def load_link(conn, link_id: int):
    link = conn.execute("SELECT * FROM refund_links WHERE id = ?", (link_id,)).fetchone()
    if link is None:
        raise ReviewError("没有找到这条待确认的退款。")
    return link, tx(conn, link["original_tx_id"]), tx(conn, link["refund_tx_id"])


def has_active_link(conn, refund_id: int) -> bool:
    return (
        conn.execute(
            f"SELECT id FROM refund_links WHERE refund_tx_id = ? AND status IN {ACTIVE}",
            (refund_id,),
        ).fetchone()
        is not None
    )


def rejected_originals(conn, refund_id: int) -> set[int]:
    return {
        int(r["original_tx_id"])
        for r in conn.execute(
            "SELECT original_tx_id FROM refund_links WHERE refund_tx_id = ? AND status = 'rejected'",
            (refund_id,),
        )
    }


def outs(conn, refund, rejected: set[int], extra_sql: str, extra_args: tuple):
    rows = conn.execute(
        f"""
        SELECT * FROM transactions
        WHERE deleted = 0 AND id != ? AND platform = ? AND direction = 'out'
          AND refund_match_status != 'confirmed' AND {extra_sql}
        """,
        (refund["id"], refund["platform"], *extra_args),
    ).fetchall()
    return keep_originals(rows, rejected)


def earlier_unique(conn, refund, merchant: str, recent_start: str, rejected: set[int]):
    rows = outs(conn, refund, rejected, "amount_cents = ? AND transacted_at < ?", (refund["amount_cents"], recent_start))
    return [
        row
        for row in rows
        if normalize_merchant(row["merchant"]) == merchant and row["transacted_at"] <= refund["transacted_at"]
    ]


def keep_originals(rows, rejected: set[int]):
    return [
        row
        for row in rows
        if int(row["id"]) not in rejected and not is_failed_status(row["status"]) and remaining(row) > 0
    ]


def closest(rows, refund):
    target = parse_time(refund["transacted_at"])
    return min(rows, key=lambda row: abs((parse_time(row["transacted_at"]) - target).total_seconds()))


def mark_pair(conn, original_id: int, refund_id: int, method: str, now: str) -> None:
    for tx_id, other in ((original_id, refund_id), (refund_id, original_id)):
        conn.execute(
            """
            UPDATE transactions
            SET refund_candidate = 1, refund_match_status = 'suspected',
                refund_match_tx_id = ?, refund_match_method = ?,
                refund_updated_at = ?, updated_at = ?
            WHERE id = ? AND refund_match_status NOT IN ('confirmed', 'partial')
            """,
            (other, method, now, now, tx_id),
        )


def set_expense_offset(conn, expense, total: int, status: str, method: str, now: str, match_id: int | None = None) -> None:
    conn.execute(
        """
        UPDATE transactions
        SET refund_offset_cents = ?, refund_match_status = ?, refund_candidate = 1,
            refund_match_method = ?, refund_match_tx_id = COALESCE(?, refund_match_tx_id),
            refund_updated_at = ?, updated_at = ?
        WHERE id = ?
        """,
        (total, status, method, match_id, now, now, int(expense["id"])),
    )


def set_return_side(conn, refund, original, status: str, method: str, now: str) -> None:
    conn.execute(
        """
        UPDATE transactions
        SET refund_match_status = ?, refund_match_tx_id = ?, refund_candidate = 1,
            refund_match_method = ?, refund_updated_at = ?, updated_at = ?
        WHERE id = ?
        """,
        (status, int(original["id"]), method, now, now, int(refund["id"])),
    )


def mark_rejected(
    conn, tx_id: int, now: str, *, drop_candidate: bool = False, clear_match: bool = True, method: str | None = None
) -> None:
    parts = ["refund_match_status = 'rejected'", "refund_updated_at = ?", "updated_at = ?"]
    args: list = [now, now]
    if drop_candidate:
        parts.insert(0, "refund_candidate = 0")
    if method is not None:
        parts.append("refund_match_method = ?")
        args.append(method)
    if clear_match:
        parts.append("refund_match_tx_id = NULL")
    args.append(tx_id)
    conn.execute(f"UPDATE transactions SET {', '.join(parts)} WHERE id = ?", args)


def merchants_close(left: str | None, right: str | None) -> bool:
    a, b = normalize_merchant(left), normalize_merchant(right)
    if not a or not b:
        return False
    if a == b:
        return True
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    return len(short) >= 2 and short in long_


def link_method(original: sqlite3.Row, refund) -> str:
    overlap = order_keys(original) & order_keys(refund)
    mo = (original["merchant_order_id"] or "").strip()
    return "merchant_order" if mo and mo in overlap else "order_id"


def income_refunds(conn) -> list[sqlite3.Row]:
    return [
        row
        for row in conn.execute("SELECT * FROM transactions WHERE deleted = 0 AND direction = 'in' ORDER BY transacted_at, id")
        if "退款" in " ".join(str(row[k] or "") for k in ("status", "tx_type", "description", "merchant"))
    ]


def linked_refund_ids(conn) -> set[int]:
    return {
        int(r["refund_tx_id"])
        for r in conn.execute(f"SELECT refund_tx_id FROM refund_links WHERE status IN {ACTIVE}")
    }


def returns_in_window(conn, original: sqlite3.Row, stated: int) -> list[sqlite3.Row]:
    start, end = parse_time(original["transacted_at"]), parse_time(original["transacted_at"]) + WINDOW
    return [
        row
        for row in income_refunds(conn)
        if row["platform"] == original["platform"]
        and start <= parse_time(row["transacted_at"]) <= end
        and int(row["amount_cents"]) == stated
    ]


def ids_on_cards(cases: list[dict]) -> set[int]:
    ids: set[int] = set()
    for case in cases:
        if case.get("refund"):
            ids.add(int(case["refund"]["id"]))
        for row in case.get("refund_returns") or []:
            ids.add(int(row["id"]))
    return ids


def parse_time(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%d %H:%M:%S")


def blank_remark(value: str | None) -> bool:
    text = (value or "").strip()
    return text in {"", "/", "-", "无", "无备注"}


def transfer_like(row: sqlite3.Row) -> bool:
    blob = " ".join(str(row[k] or "") for k in ("tx_type", "description", "merchant", "status"))
    return "转账" in blob or not normalize_merchant(row["merchant"])


def transfer_time_ok(original: sqlite3.Row, refund: sqlite3.Row) -> bool:
    """Original should precede the return; allow at most 2 minutes of clock skew."""
    original_at = parse_time(original["transacted_at"])
    refund_at = parse_time(refund["transacted_at"])
    if refund_at < original_at - TRANSFER_CLOCK_SKEW:
        return False
    return abs((original_at - refund_at).total_seconds()) <= TRANSFER_WINDOW.total_seconds()


def transfer_score(original: sqlite3.Row, refund: sqlite3.Row) -> int:
    """Score a nameless/mismatched transfer pair. Amount must already be exact."""
    if int(original["amount_cents"]) != int(refund["amount_cents"]):
        return 0
    if not transfer_time_ok(original, refund):
        return 0
    delta = abs((parse_time(original["transacted_at"]) - parse_time(refund["transacted_at"])).total_seconds())
    if delta > TRANSFER_WINDOW.total_seconds():
        return 0
    left, right = original["remark"], refund["remark"]
    if not blank_remark(left) and not blank_remark(right) and left.strip() != right.strip():
        return 0
    if delta == 0 or (
        original["transacted_at"][:16] == refund["transacted_at"][:16]
    ):
        score = TRANSFER_WEIGHTS["same_minute"]
    elif delta <= 5 * 60:
        score = TRANSFER_WEIGHTS["within_5_minutes"]
    else:
        score = TRANSFER_WEIGHTS["within_15_minutes"]
    if not blank_remark(left) and not blank_remark(right):
        score += TRANSFER_WEIGHTS["remark_equal"]
    elif blank_remark(left) and blank_remark(right):
        score += TRANSFER_WEIGHTS["remark_both_empty"]
    else:
        score += TRANSFER_WEIGHTS["remark_one_empty"]
    if transfer_like(original) or transfer_like(refund):
        score += TRANSFER_WEIGHTS["transfer_type"]
    return score


def original_blocked_for_transfer(conn, original: sqlite3.Row) -> bool:
    if original["refund_match_status"] in {"confirmed", "partial"}:
        return True
    if int(original["refund_offset_cents"] or 0) > 0:
        return True
    active = conn.execute(
        f"""
        SELECT id FROM refund_links
        WHERE original_tx_id = ? AND status IN {ACTIVE}
        """,
        (int(original["id"]),),
    ).fetchone()
    return active is not None


def transfer_originals(conn, refund, rejected: set[int]) -> list[sqlite3.Row]:
    """Exact-amount originals inside the tight transfer window that clear the score threshold."""
    if has_active_link(conn, int(refund["id"])):
        return []
    when = parse_time(refund["transacted_at"])
    low = (when - TRANSFER_WINDOW).strftime("%Y-%m-%d %H:%M:%S")
    high = (when + TRANSFER_WINDOW).strftime("%Y-%m-%d %H:%M:%S")
    rows = conn.execute(
        """
        SELECT * FROM transactions
        WHERE deleted = 0 AND direction = 'out' AND platform = ?
          AND amount_cents = ? AND transacted_at >= ? AND transacted_at <= ?
          AND id != ?
        """,
        (refund["platform"], int(refund["amount_cents"]), low, high, int(refund["id"])),
    ).fetchall()
    scored = []
    for row in keep_originals(rows, rejected):
        if original_blocked_for_transfer(conn, row):
            continue
        if remaining(row) != int(refund["amount_cents"]):
            continue
        if merchants_close(row["merchant"], refund["merchant"]):
            continue
        score = transfer_score(row, refund)
        if score >= TRANSFER_SCORE_THRESHOLD:
            scored.append(row)
    scored.sort(key=lambda row: (row["transacted_at"], int(row["id"])))
    return scored


def unique_transfer_original(conn, refund, rejected: set[int]) -> sqlite3.Row | None:
    rows = transfer_originals(conn, refund, rejected)
    return rows[0] if len(rows) == 1 else None
