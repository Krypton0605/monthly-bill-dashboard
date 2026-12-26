"""Confirm a category or an income bucket, and remember the choice."""

from __future__ import annotations

import sqlite3

from app.categorize import merchant_matches, normalize_merchant
from app.constants import INCOME_BUCKETS, MAJORS, is_allowed_subcategory
from app.db import utc_now
from app.refunds import ReviewError


def confirm_category(
    conn: sqlite3.Connection,
    tx_id: int,
    category: str,
    subcategory: str,
    remember: bool = True,
) -> dict:
    if category not in MAJORS:
        raise ReviewError("大类只能是衣、食、住、行、其他。")
    subcategory = (subcategory or "").strip()
    if not is_allowed_subcategory(category, subcategory):
        raise ReviewError("小类和大类对不上，或自己输入的小类为空、过长。")
    row = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
    if row is None:
        raise ReviewError("没有找到这笔流水。")
    if row["direction"] != "out":
        raise ReviewError("只有支出才归到衣食住行。中性交易和收入请在收入里处理。")
    now = utc_now()
    normalized = normalize_merchant(row["merchant"])
    if not remember or not normalized:
        if remember and normalized:
            _write_category(conn, normalized, category, subcategory, now)
        conn.execute(
            """
            UPDATE transactions
            SET confirmed_category = ?, confirmed_subcategory = ?,
                suggested_category = ?, suggested_subcategory = ?,
                suggestion_confidence = 0.95,
                category_updated_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (category, subcategory, category, subcategory, now, now, tx_id),
        )
        return {"updated_count": 1, "remembered_merchant": ""}
    _write_category(conn, normalized, category, subcategory, now)
    candidates = conn.execute(
        """
        SELECT id, merchant FROM transactions
        WHERE deleted = 0 AND direction = 'out' AND (id = ? OR confirmed_category IS NULL)
        """,
        (tx_id,),
    ).fetchall()
    target_ids = [
        int(item["id"])
        for item in candidates
        if int(item["id"]) == tx_id or normalize_merchant(item["merchant"]) == normalized
    ]
    placeholders = ",".join("?" for _ in target_ids)
    conn.execute(
        f"""
        UPDATE transactions
        SET confirmed_category = ?, confirmed_subcategory = ?,
            suggested_category = ?, suggested_subcategory = ?,
            suggestion_confidence = 0.95,
            category_updated_at = ?, updated_at = ?
        WHERE id IN ({placeholders})
        """,
        (category, subcategory, category, subcategory, now, now, *target_ids),
    )
    return {"updated_count": len(target_ids), "remembered_merchant": normalized}


def confirm_income(
    conn: sqlite3.Connection,
    tx_id: int,
    bucket: str,
    whitelist: bool,
    user_note: str | None = None,
) -> None:
    if bucket not in INCOME_BUCKETS:
        raise ReviewError("收入分类不在约定的几种里。")
    row = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
    if row is None:
        raise ReviewError("没有找到这笔流水。")
    if row["direction"] == "out":
        raise ReviewError("这笔是支出，请在分类里处理。")
    if row["direction"] == "neutral":
        raise ReviewError("中性交易（不计收支）不需要分类，也不会计入收支。")
    cleaned_note: str | None = None
    if user_note is not None:
        cleaned_note = str(user_note or "").strip()
        if len(cleaned_note) > MAX_USER_NOTE_LENGTH:
            raise ReviewError(f"备注最多 {MAX_USER_NOTE_LENGTH} 个字。")
    now = utc_now()
    if cleaned_note is not None:
        conn.execute(
            """
            UPDATE transactions
            SET confirmed_income_bucket = ?, suggested_income_bucket = ?, user_note = ?,
                category_updated_at = ?, note_updated_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (bucket, bucket, cleaned_note, now, now, now, tx_id),
        )
    else:
        conn.execute(
            """
            UPDATE transactions
            SET confirmed_income_bucket = ?, suggested_income_bucket = ?,
                category_updated_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (bucket, bucket, now, now, tx_id),
        )
    merchant = normalize_merchant(row["merchant"])
    if whitelist and merchant:
        _write_whitelist(conn, merchant, row["platform"], bucket, now)
        candidates = conn.execute(
            """
            SELECT id, merchant FROM transactions
            WHERE deleted = 0 AND direction = 'in' AND confirmed_income_bucket IS NULL AND refund_candidate = 0
            """
        ).fetchall()
        target_ids = [int(item["id"]) for item in candidates if normalize_merchant(item["merchant"]) == merchant]
        if target_ids:
            placeholders = ",".join("?" for _ in target_ids)
            conn.execute(
                f"""
                UPDATE transactions
                SET confirmed_income_bucket = ?, suggested_income_bucket = ?,
                    category_updated_at = ?, updated_at = ?
                WHERE id IN ({placeholders})
                """,
                (bucket, bucket, now, now, *target_ids),
            )


def lookup_user_category(conn: sqlite3.Connection, merchant: str):
    if not normalize_merchant(merchant):
        return None
    rows = conn.execute(
        """
        SELECT * FROM merchant_rules
        WHERE enabled = 1 AND source = 'user' AND match_type = 'exact'
          AND platform IS NULL
        ORDER BY priority DESC, id DESC
        """
    ).fetchall()
    for row in rows:
        if merchant_matches(merchant, row["pattern"], "exact"):
            return row
    return None


def lookup_whitelist(conn: sqlite3.Connection, merchant: str, platform: str):
    normalized = normalize_merchant(merchant)
    if not normalized:
        return None
    rows = conn.execute(
        """
        SELECT * FROM counterparty_whitelist
        WHERE platform IS NULL OR platform = ?
        ORDER BY CASE WHEN platform = ? THEN 0 ELSE 1 END, id DESC
        """,
        (platform, platform),
    ).fetchall()
    for row in rows:
        if normalize_merchant(row["counterparty"]) == normalized:
            return row
    return None


def _write_category(conn, merchant: str, category: str, subcategory: str, now: str) -> None:
    merchant = normalize_merchant(merchant)
    if not merchant:
        return
    existing = conn.execute(
        """
        SELECT id FROM merchant_rules
        WHERE pattern = ? AND match_type = 'exact' AND source = 'user' AND platform IS NULL
        """,
        (merchant,),
    ).fetchone()
    if existing:
        conn.execute(
            """
            UPDATE merchant_rules
            SET category = ?, subcategory = ?, priority = 1000, enabled = 1
            WHERE id = ?
            """,
            (category, subcategory, existing["id"]),
        )
        return
    conn.execute(
        """
        INSERT INTO merchant_rules (
            pattern, match_type, category, subcategory, platform, priority, source, enabled, created_at
        ) VALUES (?, 'exact', ?, ?, NULL, 1000, 'user', 1, ?)
        """,
        (merchant, category, subcategory, now),
    )


def _write_whitelist(conn, merchant: str, platform: str, bucket: str, now: str) -> None:
    merchant = normalize_merchant(merchant)
    if not merchant:
        return
    existing = conn.execute(
        """
        SELECT id FROM counterparty_whitelist
        WHERE counterparty = ? AND ifnull(platform, '') = ''
        """,
        (merchant,),
    ).fetchone()
    if existing:
        conn.execute(
            "UPDATE counterparty_whitelist SET income_bucket = ?, note = ? WHERE id = ?",
            (bucket, "审核时加入", existing["id"]),
        )
        return
    conn.execute(
        """
        INSERT INTO counterparty_whitelist (counterparty, platform, income_bucket, note, created_at)
        VALUES (?, NULL, ?, '审核时加入', ?)
        """,
        (merchant, bucket, now),
    )


MAX_USER_NOTE_LENGTH = 500


def update_user_note(conn: sqlite3.Connection, tx_id: int, user_note: str) -> str:
    row = conn.execute("SELECT id, direction FROM transactions WHERE id = ?", (tx_id,)).fetchone()
    if row is None:
        raise ReviewError("没有找到这笔流水。")
    if row["direction"] not in {"in", "out"}:
        raise ReviewError("只有收入或支出流水可以写备注。")
    cleaned = str(user_note or "").strip()
    if len(cleaned) > MAX_USER_NOTE_LENGTH:
        raise ReviewError(f"备注最多 {MAX_USER_NOTE_LENGTH} 个字。")
    now = utc_now()
    conn.execute(
        "UPDATE transactions SET user_note = ?, note_updated_at = ?, updated_at = ? WHERE id = ?",
        (cleaned, now, now, tx_id),
    )
    return cleaned
