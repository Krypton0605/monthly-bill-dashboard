"""Turn a parsed official export into ledger rows.

Dedup is by platform transaction order id. A WeChat row and an Alipay row
with the same amount and a close timestamp are flagged, never deleted.
"""

from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from app.categorize import is_yuebao_income, match_rule, suggest
from app.constants import CROSS_PLATFORM_WINDOW_SECONDS, PLATFORM_LABELS
from app.db import session, utc_now
from app.parsing import ParseResult, ParsedTransaction, parse_upload
from app.refunds import match_pending
from app.reviews import lookup_user_category, lookup_whitelist


@dataclass
class ImportOutcome:
    platform: str
    layout: str
    filename: str
    batch_id: int
    parsed_count: int
    inserted_count: int
    duplicate_count: int
    cross_platform_flags: int
    period_start: str | None
    period_end: str | None
    months: list[str]
    message: str

    def as_dict(self) -> dict:
        return {
            "ok": True,
            "platform": self.platform,
            "platform_label": PLATFORM_LABELS.get(self.platform, self.platform),
            "layout": self.layout,
            "filename": self.filename,
            "batch_id": self.batch_id,
            "parsed_count": self.parsed_count,
            "inserted_count": self.inserted_count,
            "duplicate_count": self.duplicate_count,
            "cross_platform_flags": self.cross_platform_flags,
            "period_start": self.period_start,
            "period_end": self.period_end,
            "months": self.months,
            "message": self.message,
        }


def import_bytes(
    db_path: Path,
    filename: str,
    data: bytes,
    password: str | None,
    sync_path: Path | None = None,
) -> ImportOutcome:
    parsed = parse_upload(filename, data, password)
    with session(db_path) as conn:
        return _apply(conn, parsed, filename, data, sync_path=sync_path)


def _apply(
    conn: sqlite3.Connection,
    parsed: ParseResult,
    filename: str,
    data: bytes,
    sync_path: Path | None = None,
) -> ImportOutcome:
    now = utc_now()
    rules = conn.execute(
        "SELECT * FROM merchant_rules WHERE enabled = 1"
    ).fetchall()
    digest = hashlib.sha256(data).hexdigest()
    safe_name = Path(filename or parsed.filename or "upload").name[:180] or "upload"
    times = [item.transacted_at for item in parsed.transactions]
    period_start = min(times) if times else None
    period_end = max(times) if times else None
    months = sorted({item.transacted_at[:7] for item in parsed.transactions})
    cursor = conn.execute(
        """
        INSERT INTO import_batches (
            platform, layout, filename, file_sha256, source, imported_at,
            parsed_count, inserted_count, duplicate_count, cross_platform_flags,
            period_start, period_end, note
        ) VALUES (?, ?, ?, ?, 'upload', ?, ?, 0, 0, 0, ?, ?, ?)
        """,
        (
            parsed.platform,
            parsed.layout,
            safe_name,
            digest,
            now,
            len(parsed.transactions),
            period_start,
            period_end,
            f"layout={parsed.layout}",
        ),
    )
    batch_id = int(cursor.lastrowid)
    inserted_ids: list[int] = []
    duplicates = 0
    for item in parsed.transactions:
        suggestion = suggest(item, rules)
        confirmed_category = None
        confirmed_subcategory = None
        confirmed_bucket = None
        confidence = suggestion.confidence
        if item.direction == "out":
            learned = lookup_user_category(conn, item.merchant)
            if learned is not None:
                confirmed_category = learned["category"]
                confirmed_subcategory = learned["subcategory"]
                suggestion.category = confirmed_category
                suggestion.subcategory = confirmed_subcategory
                confidence = 0.95
            else:
                hit = match_rule(item, rules)
                auto_confirm = hit is not None and (
                    hit["match_type"] in {"merchant_exact", "merchant_contains"}
                    or hit["pattern"] == "中国移动"
                )
                if auto_confirm:
                    confirmed_category = hit["category"]
                    confirmed_subcategory = hit["subcategory"]
                    suggestion.category = confirmed_category
                    suggestion.subcategory = confirmed_subcategory
                    confidence = 0.95
        elif item.direction == "in":
            if is_yuebao_income(item):
                confirmed_bucket = "余额宝收入"
                suggestion.income_bucket = "余额宝收入"
                confidence = 0.95
            elif not suggestion.refund_candidate:
                listed = lookup_whitelist(conn, item.merchant, item.platform)
                if listed is not None:
                    confirmed_bucket = listed["income_bucket"]
                    suggestion.income_bucket = confirmed_bucket
        fingerprint = _fingerprint(item)
        try:
            inserted = conn.execute(
                """
                INSERT INTO transactions (
                    platform, order_id, merchant_order_id, transacted_at, merchant, description,
                    amount_cents, direction, payment_method, status, tx_type, platform_category,
                    counterparty_account, remark, fund_status, refunded_amount_cents, service_fee_cents,
                    raw_category, raw_subcategory, suggested_category, suggested_subcategory,
                    confirmed_category, confirmed_subcategory, suggested_income_bucket, confirmed_income_bucket,
                    refund_candidate, refund_match_status, suggestion_confidence, import_batch_id,
                    dedup_fingerprint, source_row, created_at, updated_at
                ) VALUES (
                    ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, NULL, ?, ?,
                    ?, ?, ?, ?,
                    ?, 'none', ?, ?,
                    ?, ?, ?, ?
                )
                """,
                (
                    item.platform,
                    item.order_id,
                    item.merchant_order_id,
                    item.transacted_at,
                    item.merchant,
                    item.description,
                    item.amount_cents,
                    item.direction,
                    item.payment_method,
                    item.status,
                    item.tx_type,
                    item.platform_category,
                    item.counterparty_account,
                    item.remark,
                    item.fund_status,
                    item.refunded_amount_cents,
                    item.service_fee_cents,
                    item.platform_category or None,
                    suggestion.category,
                    suggestion.subcategory,
                    confirmed_category,
                    confirmed_subcategory,
                    suggestion.income_bucket,
                    confirmed_bucket,
                    1 if suggestion.refund_candidate else 0,
                    confidence,
                    batch_id,
                    fingerprint,
                    item.source_row,
                    now,
                    now,
                ),
            )
        except sqlite3.IntegrityError:
            existing = conn.execute(
                "SELECT id, deleted, deleted_updated_at, updated_at FROM transactions WHERE dedup_fingerprint = ?",
                (fingerprint,),
            ).fetchone()
            if existing is not None and int(existing["deleted"] or 0) == 1:
                from app.icloud_sync import next_later_iso, remote_deleted_timestamp

                remote_del_ts = remote_deleted_timestamp(fingerprint, sync_path)
                revive_ts = next_later_iso(
                    existing["deleted_updated_at"],
                    existing["updated_at"],
                    remote_del_ts,
                )
                conn.execute(
                    """
                    UPDATE transactions
                    SET deleted = 0, deleted_updated_at = ?, updated_at = ?, import_batch_id = ?
                    WHERE id = ?
                    """,
                    (revive_ts, revive_ts, batch_id, int(existing["id"])),
                )
                inserted_ids.append(int(existing["id"]))
                continue
            duplicates += 1
            continue
        inserted_ids.append(int(inserted.lastrowid))

    flags = _flag_cross_platform(conn, inserted_ids, now)
    match_pending(conn)
    conn.execute(
        """
        UPDATE import_batches
        SET inserted_count = ?, duplicate_count = ?, cross_platform_flags = ?
        WHERE id = ?
        """,
        (len(inserted_ids), duplicates, flags, batch_id),
    )
    message = _message(parsed.platform, len(inserted_ids), duplicates, flags, months)
    return ImportOutcome(
        platform=parsed.platform,
        layout=parsed.layout,
        filename=safe_name,
        batch_id=batch_id,
        parsed_count=len(parsed.transactions),
        inserted_count=len(inserted_ids),
        duplicate_count=duplicates,
        cross_platform_flags=flags,
        period_start=period_start,
        period_end=period_end,
        months=months,
        message=message,
    )


def _fingerprint(item: ParsedTransaction) -> str:
    if item.order_id:
        return f"{item.platform}|order|{item.order_id}"
    raw = "|".join(
        (
            item.platform,
            item.transacted_at,
            str(item.amount_cents),
            item.direction,
            item.merchant,
            item.description,
            item.merchant_order_id,
        )
    )
    return item.platform + "|hash|" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _flag_cross_platform(conn: sqlite3.Connection, new_ids: list[int], now: str) -> int:
    created = 0
    window = timedelta(seconds=CROSS_PLATFORM_WINDOW_SECONDS)
    for tx_id in new_ids:
        row = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
        if row is None or row["direction"] not in {"out", "in"} or row["amount_cents"] <= 0:
            continue
        when = datetime.strptime(row["transacted_at"], "%Y-%m-%d %H:%M:%S")
        low = (when - window).strftime("%Y-%m-%d %H:%M:%S")
        high = (when + window).strftime("%Y-%m-%d %H:%M:%S")
        peers = conn.execute(
            """
            SELECT id FROM transactions
            WHERE id != ?
              AND platform != ?
              AND direction = ?
              AND amount_cents = ?
              AND transacted_at >= ?
              AND transacted_at <= ?
            """,
            (tx_id, row["platform"], row["direction"], row["amount_cents"], low, high),
        ).fetchall()
        for peer in peers:
            left, right = sorted((tx_id, int(peer["id"])))
            cursor = conn.execute(
                """
                INSERT OR IGNORE INTO suspected_duplicates
                    (tx_id_a, tx_id_b, reason, status, created_at)
                VALUES (?, ?, 'same_amount_close_time', 'open', ?)
                """,
                (left, right, now),
            )
            if cursor.rowcount > 0:
                created += 1
    return created


def _message(platform: str, inserted: int, duplicates: int, flags: int, months: list[str]) -> str:
    label = PLATFORM_LABELS.get(platform, platform)
    if inserted == 0 and duplicates > 0:
        text = f"识别为{label}。没有写入新记录。这 {duplicates} 笔和已有流水的交易单号相同，已跳过。"
    elif duplicates:
        text = f"识别为{label}。写入 {inserted} 笔，跳过 {duplicates} 笔重复。"
    else:
        text = f"识别为{label}。写入 {inserted} 笔。"
    if flags:
        text += f"另外标出 {flags} 对可能重复的微信/支付宝流水（时间接近、金额相同），没有删除。"
    if len(months) == 1:
        text += f"这些流水在 {months[0]}。"
    elif months:
        text += f"这些流水从 {months[0]} 到 {months[-1]}。"
    return text

