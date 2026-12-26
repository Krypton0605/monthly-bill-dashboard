"""iCloud Drive bidirectional JSON sync for the iPhone companion app.

Reads and atomically writes a single JSON snapshot in iCloud Drive:
  ~/Library/Mobile Documents/com~apple~CloudDocs/月末账单工作台/bill-workbench-sync.json

Conflict strategy: Last-Write-Wins per transaction `id` (dedup_fingerprint)
based on UTC ISO-8601 `updated_at`. Soft-deletes (`deleted: true`) propagate
and hide records from Mac & iPhone views without losing tombstones.
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from app.constants import DEFAULT_SUB, INCOME_BUCKETS, MAJORS, PLATFORM_LABELS, is_allowed_subcategory
from app.db import utc_now
from app.refunds import match_pending
from app.reporting import (
    _direction_label,
    _flagged_ids,
    _folded,
    counts_as_spending,
    expense_category,
    expense_slice,
    income_category,
    is_offset_refund_income,
    net_spend_cents,
)

SYNC_SCHEMA_VERSION = 1
SYNC_APP_IDENTIFIER = "local.krypton.billworkbench"
SYNC_FOLDER_NAME = "月末账单工作台"
SYNC_FILENAME = "bill-workbench-sync.json"
ICLOUD_DRIVE_ROOT = Path.home() / "Library" / "Mobile Documents" / "com~apple~CloudDocs"
ALLOWED_REFUND_STATUSES = frozenset({"none", "suspected", "confirmed", "rejected", "partial"})
MAX_USER_NOTE_LENGTH = 200


class SyncError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def default_icloud_sync_path() -> Path:
    override = os.environ.get("WORKBENCH_ICLOUD_SYNC_PATH", "").strip()
    if override:
        return Path(override).expanduser()
    return ICLOUD_DRIVE_ROOT / SYNC_FOLDER_NAME / SYNC_FILENAME


def icloud_drive_available(target_path: Path | None = None) -> bool:
    if target_path is not None:
        return True
    if os.environ.get("WORKBENCH_ICLOUD_SYNC_PATH", "").strip():
        return True
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    return ICLOUD_DRIVE_ROOT.is_dir()


def _parse_iso_utc(value: str | None) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def merge_sync_snapshot(conn: sqlite3.Connection, target_path: Path | None = None) -> dict:
    """Pull newer edits & soft-deletes from the iCloud sync JSON into local SQLite.

    Uses Last-Write-Wins by comparing each record's `updated_at` against the
    local row's `updated_at`. Never overwrites newer local edits.
    """
    dest = target_path if target_path is not None else default_icloud_sync_path()
    if target_path is None and not icloud_drive_available():
        return {"exists": False, "merged": 0, "deleted": 0, "remote_exported_at": None}
    if not dest.is_file():
        return {"exists": False, "merged": 0, "deleted": 0, "remote_exported_at": None}

    try:
        raw = json.loads(dest.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SyncError(f"读取 iCloud 同步文件失败：{exc}") from exc

    if not isinstance(raw, dict) or not isinstance(raw.get("transactions"), list):
        return {"exists": True, "merged": 0, "deleted": 0, "remote_exported_at": None}

    local_rows = {
        row["dedup_fingerprint"]: row
        for row in conn.execute("SELECT * FROM transactions").fetchall()
    }

    merged = 0
    deleted_count = 0

    for item in raw["transactions"]:
        if not isinstance(item, dict):
            continue
        record_id = item.get("id")
        if not isinstance(record_id, str) or record_id not in local_rows:
            continue

        local = local_rows[record_id]
        remote_ts = _parse_iso_utc(item.get("updated_at"))
        local_ts = _parse_iso_utc(local["updated_at"])
        if remote_ts is None:
            continue
        if local_ts is not None and remote_ts <= local_ts:
            continue

        remote_updated_at = str(item["updated_at"]).strip()
        remote_deleted = 1 if bool(item.get("deleted")) else 0
        direction = local["direction"]

        # Editable fields with validation against product taxonomy
        user_note = str(item.get("user_note") or "").strip()[:MAX_USER_NOTE_LENGTH]

        confirmed_cat = local["confirmed_category"]
        confirmed_sub = local["confirmed_subcategory"]
        confirmed_income = local["confirmed_income_bucket"]

        if direction == "out":
            raw_cat = item.get("confirmed_category")
            raw_sub = item.get("confirmed_subcategory")
            if raw_cat in MAJORS:
                confirmed_cat = raw_cat
                sub_text = (raw_sub or "").strip() if isinstance(raw_sub, str) else ""
                if is_allowed_subcategory(confirmed_cat, sub_text):
                    confirmed_sub = sub_text
                else:
                    confirmed_sub = DEFAULT_SUB.get(confirmed_cat)
            elif raw_cat is None:
                confirmed_cat = None
                confirmed_sub = None
        elif direction == "in":
            raw_bucket = item.get("confirmed_income_bucket")
            if raw_bucket in INCOME_BUCKETS:
                confirmed_income = raw_bucket
            elif raw_bucket is None:
                confirmed_income = None

        refund_status = local["refund_match_status"]
        raw_refund_status = item.get("refund_status")
        if isinstance(raw_refund_status, str) and raw_refund_status in ALLOWED_REFUND_STATUSES:
            refund_status = raw_refund_status

        refund_offset = int(local["refund_offset_cents"] or 0)
        raw_offset = item.get("refund_offset_cents")
        if isinstance(raw_offset, int) and not isinstance(raw_offset, bool):
            refund_offset = max(0, min(int(local["amount_cents"]), raw_offset))

        conn.execute(
            """
            UPDATE transactions
            SET confirmed_category = ?,
                confirmed_subcategory = ?,
                confirmed_income_bucket = ?,
                user_note = ?,
                refund_match_status = ?,
                refund_offset_cents = ?,
                deleted = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                confirmed_cat,
                confirmed_sub,
                confirmed_income,
                user_note,
                refund_status,
                refund_offset,
                remote_deleted,
                remote_updated_at,
                int(local["id"]),
            ),
        )
        merged += 1
        if remote_deleted:
            deleted_count += 1

    return {
        "exists": True,
        "merged": merged,
        "deleted": deleted_count,
        "remote_exported_at": raw.get("exported_at"),
    }


def build_sync_snapshot(conn: sqlite3.Connection) -> dict:
    """Serialize the full ledger (including soft-delete tombstones) into a versioned JSON dict."""
    match_pending(conn)
    rows = conn.execute(
        """
        SELECT * FROM transactions
        ORDER BY transacted_at DESC, id DESC
        """
    ).fetchall()
    flagged = _flagged_ids(conn, [row["id"] for row in rows])
    months_set: set[str] = set()
    items: list[dict] = []

    for row in rows:
        is_deleted = bool(row["deleted"]) if "deleted" in row.keys() else False
        transacted_at = row["transacted_at"]
        month = transacted_at[:7]
        date = transacted_at[:10]
        time_str = transacted_at[11:16]
        if len(month) == 7 and not is_deleted:
            months_set.add(month)

        direction = row["direction"]
        if direction == "out":
            eff_cat = expense_category(row)
            eff_sub = expense_slice(row)[1]
            eff_income = None
        elif direction == "in":
            eff_cat = None
            eff_sub = None
            eff_income = income_category(row)
        else:
            eff_cat = None
            eff_sub = None
            eff_income = None

        items.append(
            {
                "id": row["dedup_fingerprint"],
                "local_id": int(row["id"]),
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
                "deleted": is_deleted,
                "platform": row["platform"],
                "platform_label": PLATFORM_LABELS.get(row["platform"], row["platform"]),
                "transacted_at": transacted_at,
                "month": month,
                "date": date,
                "time": time_str,
                "merchant": row["merchant"] or "",
                "description": row["description"] or "",
                "amount_cents": int(row["amount_cents"]),
                "net_cents": net_spend_cents(row),
                "direction": direction,
                "direction_label": _direction_label(row),
                "counts_as_spending": counts_as_spending(row),
                "is_offset_refund_income": is_offset_refund_income(row),
                "status": row["status"] or "",
                "payment_method": row["payment_method"] or "",
                "order_id": row["order_id"] or "",
                "merchant_order_id": row["merchant_order_id"] or "",
                "confirmed_category": row["confirmed_category"],
                "confirmed_subcategory": row["confirmed_subcategory"],
                "suggested_category": row["suggested_category"],
                "suggested_subcategory": row["suggested_subcategory"],
                "effective_category": eff_cat,
                "effective_subcategory": eff_sub,
                "confirmed_income_bucket": row["confirmed_income_bucket"],
                "suggested_income_bucket": row["suggested_income_bucket"],
                "effective_income_bucket": eff_income,
                "refund_status": row["refund_match_status"] or "none",
                "refund_offset_cents": int(row["refund_offset_cents"] or 0),
                "folded": _folded(row),
                "cross_platform": row["id"] in flagged,
                "remark": row["remark"] or "",
                "user_note": row["user_note"] if "user_note" in row.keys() and row["user_note"] else "",
            }
        )

    exported_at = utc_now()
    return {
        "schema_version": SYNC_SCHEMA_VERSION,
        "app_identifier": SYNC_APP_IDENTIFIER,
        "exported_at": exported_at,
        "source": "mac-workbench",
        "available_months": sorted(months_set),
        "transaction_count": sum(1 for item in items if not item["deleted"]),
        "transactions": items,
    }


def write_sync_snapshot(conn: sqlite3.Connection, target_path: Path | None = None) -> dict:
    """Merge newer iPhone edits first, then atomically write the unified snapshot to iCloud Drive."""
    dest = target_path if target_path is not None else default_icloud_sync_path()
    if target_path is None and not icloud_drive_available():
        raise SyncError(
            "本机未找到 iCloud Drive 目录（~/Library/Mobile Documents/com~apple~CloudDocs）。"
            "请先在「系统设置 → Apple 账户 → iCloud」中开启 iCloud 云盘，或使用「下载同步 JSON」手动拷贝。"
        )

    # CRITICAL ORDER: pull & merge any newer iPhone edits BEFORE writing back,
    # so Mac's auto-sync never clobbers edits just made on iPhone!
    merge_info = {"merged": 0, "deleted": 0}
    if dest.is_file():
        merge_info = merge_sync_snapshot(conn, dest)

    snapshot = build_sync_snapshot(conn)
    payload = json.dumps(snapshot, ensure_ascii=False, indent=2).encode("utf-8")

    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".bill-sync-", suffix=".tmp", dir=str(dest.parent))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, dest)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
    except OSError as exc:
        raise SyncError(f"写入 iCloud 同步文件失败：{exc}") from exc

    return {
        "ok": True,
        "path": str(dest),
        "folder": SYNC_FOLDER_NAME,
        "filename": dest.name,
        "exported_at": snapshot["exported_at"],
        "transaction_count": snapshot["transaction_count"],
        "available_months": snapshot["available_months"],
        "merged_from_icloud": merge_info["merged"],
        "deleted_from_icloud": merge_info["deleted"],
    }


def get_sync_status(target_path: Path | None = None) -> dict:
    """Inspect current iCloud Drive sync availability and last exported metadata."""
    dest = target_path if target_path is not None else default_icloud_sync_path()
    available = icloud_drive_available(target_path)
    result = {
        "icloud_available": available,
        "path": str(dest),
        "folder": SYNC_FOLDER_NAME,
        "filename": dest.name,
        "exists": False,
        "exported_at": None,
        "transaction_count": None,
        "available_months": [],
    }
    if not dest.is_file():
        return result
    result["exists"] = True
    try:
        data = json.loads(dest.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            result["exported_at"] = data.get("exported_at")
            result["transaction_count"] = data.get("transaction_count")
            months = data.get("available_months")
            if isinstance(months, list):
                result["available_months"] = months
    except (OSError, ValueError):
        pass
    return result
