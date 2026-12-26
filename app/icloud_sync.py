"""iCloud Drive bidirectional JSON sync with per-field Last-Write-Wins merge.

Reads and atomically writes a single JSON snapshot in iCloud Drive:
  ~/Library/Mobile Documents/com~apple~CloudDocs/月末账单工作台/bill-workbench-sync.json

Conflict strategy: per-field-group Last-Write-Wins (millisecond UTC ISO-8601):
  - category_updated_at : confirmed_category / confirmed_subcategory / confirmed_income_bucket
  - note_updated_at     : user_note
  - refund_updated_at   : refund_match_status / refund_offset_cents
  - deleted_updated_at  : deleted (soft-delete tombstone & restore)

If the sync file on disk is corrupt/truncated, it is backed up and rebuilt
automatically from the local SQLite database so sync never gets stuck.
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from datetime import datetime, timedelta, timezone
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
MAX_USER_NOTE_LENGTH = 500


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


def _is_later(remote_str: str | None, local_str: str | None) -> bool:
    r = _parse_iso_utc(remote_str)
    if r is None:
        return False
    l = _parse_iso_utc(local_str)
    if l is None:
        return True
    return r > l


def _max_iso(*values: str | None) -> str:
    best_str = ""
    best_dt: datetime | None = None
    for val in values:
        dt = _parse_iso_utc(val)
        if dt is not None and (best_dt is None or dt > best_dt):
            best_dt = dt
            best_str = str(val).strip()
    return best_str or utc_now()


def next_later_iso(*timestamps: str | None) -> str:
    """Return a UTC millisecond ISO-8601 timestamp strictly later than all given timestamps."""
    now_str = utc_now()
    now_dt = _parse_iso_utc(now_str)
    max_dt = now_dt
    bumped = False
    for val in timestamps:
        dt = _parse_iso_utc(val)
        if dt is not None and (max_dt is None or dt >= max_dt):
            max_dt = dt
            bumped = True
    if bumped and max_dt is not None:
        later = max_dt + timedelta(milliseconds=1)
        return later.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    return now_str


def remote_deleted_timestamp(record_id: str, target_path: Path | None = None) -> str | None:
    """Look up a record's deleted_updated_at / updated_at in the sync file (best-effort)."""
    dest = target_path if target_path is not None else default_icloud_sync_path()
    if target_path is None and not icloud_drive_available():
        return None
    if not dest.is_file():
        return None
    try:
        raw = json.loads(dest.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or not isinstance(raw.get("transactions"), list):
            return None
        for item in raw["transactions"]:
            if isinstance(item, dict) and item.get("id") == record_id:
                return _max_iso(item.get("deleted_updated_at"), item.get("updated_at"))
    except (OSError, ValueError):
        return None
    return None


def _remote_field_ts(item: dict, field_key: str) -> tuple[str, bool]:
    """Return (timestamp, is_explicit_field_ts).

    When the per-field timestamp key is absent (legacy format), returns
    (updated_at, False) so merge logic applies conservative non-clobbering rules.
    """
    if field_key in item:
        val = item.get(field_key)
        return (str(val).strip() if isinstance(val, str) else "", True)
    val = item.get("updated_at")
    return (str(val).strip() if isinstance(val, str) else "", False)


def _local_col(row: sqlite3.Row, key: str, default: str = "") -> str:
    if key in row.keys() and row[key]:
        return str(row[key])
    return default


def _backup_corrupt_file(dest: Path) -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    backup = dest.with_name(f"{dest.stem}.corrupt-{stamp}{dest.suffix}")
    try:
        os.replace(dest, backup)
    except OSError:
        try:
            dest.unlink(missing_ok=True)
        except OSError:
            pass


def _atomic_write_snapshot(conn: sqlite3.Connection, dest: Path) -> dict:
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
    return snapshot


def merge_sync_snapshot(conn: sqlite3.Connection, target_path: Path | None = None) -> dict:
    """Pull newer per-field edits & soft-deletes from iCloud JSON into local SQLite.

    If the sync file is corrupt, backs it up and automatically rebuilds a clean
    snapshot from local SQLite so sync self-heals instead of getting stuck.
    """
    dest = target_path if target_path is not None else default_icloud_sync_path()
    if target_path is None and not icloud_drive_available():
        return {"exists": False, "merged": 0, "deleted": 0, "corrupt_rebuilt": False, "remote_exported_at": None}
    if not dest.is_file():
        return {"exists": False, "merged": 0, "deleted": 0, "corrupt_rebuilt": False, "remote_exported_at": None}

    corrupt = False
    raw = None
    try:
        raw = json.loads(dest.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or not isinstance(raw.get("transactions"), list):
            corrupt = True
    except ValueError:
        corrupt = True
    except OSError as exc:
        raise SyncError(f"读取 iCloud 同步文件失败：{exc}") from exc

    if corrupt:
        _backup_corrupt_file(dest)
        rebuilt = _atomic_write_snapshot(conn, dest)
        return {
            "exists": True,
            "merged": 0,
            "deleted": 0,
            "corrupt_rebuilt": True,
            "remote_exported_at": rebuilt["exported_at"],
        }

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
        direction = local["direction"]

        local_cat_ts = _local_col(local, "category_updated_at")
        local_note_ts = _local_col(local, "note_updated_at")
        local_refund_ts = _local_col(local, "refund_updated_at")
        local_del_ts = _local_col(local, "deleted_updated_at")

        remote_cat_ts, has_cat_ts = _remote_field_ts(item, "category_updated_at")
        remote_note_ts, has_note_ts = _remote_field_ts(item, "note_updated_at")
        remote_refund_ts, has_refund_ts = _remote_field_ts(item, "refund_updated_at")
        remote_del_ts, has_del_ts = _remote_field_ts(item, "deleted_updated_at")

        confirmed_cat = local["confirmed_category"]
        confirmed_sub = local["confirmed_subcategory"]
        confirmed_income = local["confirmed_income_bucket"]
        user_note = local["user_note"] if "user_note" in local.keys() and local["user_note"] else ""
        refund_status = local["refund_match_status"]
        refund_offset = int(local["refund_offset_cents"] or 0)
        deleted_flag = int(local["deleted"]) if "deleted" in local.keys() else 0

        new_cat_ts = local_cat_ts
        new_note_ts = local_note_ts
        new_refund_ts = local_refund_ts
        new_del_ts = local_del_ts
        changed = False

        # 1. Category / Income bucket field group
        # Legacy files without category_updated_at never overwrite/clear already-confirmed local categories.
        cat_compare_local = local_cat_ts if has_cat_ts else _max_iso(local_cat_ts, local["updated_at"])
        if _is_later(remote_cat_ts, cat_compare_local):
            if direction == "out":
                raw_cat = item.get("confirmed_category")
                raw_sub = item.get("confirmed_subcategory")
                if raw_cat in MAJORS:
                    if has_cat_ts or confirmed_cat is None:
                        confirmed_cat = raw_cat
                        sub_text = (raw_sub or "").strip() if isinstance(raw_sub, str) else ""
                        confirmed_sub = sub_text if is_allowed_subcategory(confirmed_cat, sub_text) else DEFAULT_SUB.get(confirmed_cat)
                        new_cat_ts = remote_cat_ts
                        changed = True
                elif has_cat_ts and raw_cat is None and confirmed_cat is not None:
                    confirmed_cat = None
                    confirmed_sub = None
                    new_cat_ts = remote_cat_ts
                    changed = True
            elif direction == "in":
                raw_bucket = item.get("confirmed_income_bucket")
                if raw_bucket in INCOME_BUCKETS:
                    if has_cat_ts or confirmed_income is None:
                        confirmed_income = raw_bucket
                        new_cat_ts = remote_cat_ts
                        changed = True
                elif has_cat_ts and raw_bucket is None and confirmed_income is not None:
                    confirmed_income = None
                    new_cat_ts = remote_cat_ts
                    changed = True

        # 2. User note field group
        # Legacy files without note_updated_at only apply non-empty notes and never clear existing local notes.
        note_compare_local = local_note_ts if has_note_ts else _max_iso(local_note_ts, local["updated_at"])
        if _is_later(remote_note_ts, note_compare_local):
            cleaned_note = str(item.get("user_note") or "").strip()[:MAX_USER_NOTE_LENGTH]
            if has_note_ts:
                if cleaned_note != user_note or remote_note_ts != local_note_ts:
                    user_note = cleaned_note
                    new_note_ts = remote_note_ts
                    changed = True
            elif cleaned_note and cleaned_note != user_note:
                user_note = cleaned_note
                new_note_ts = remote_note_ts
                changed = True

        # 3. Refund status & offset field group
        # Legacy files without refund_updated_at never overwrite/clear locally confirmed refunds.
        refund_compare_local = local_refund_ts if has_refund_ts else _max_iso(local_refund_ts, local["updated_at"])
        if _is_later(remote_refund_ts, refund_compare_local):
            raw_refund_status = item.get("refund_status")
            raw_offset = item.get("refund_offset_cents")
            next_status = refund_status
            next_offset = refund_offset
            if isinstance(raw_refund_status, str) and raw_refund_status in ALLOWED_REFUND_STATUSES:
                next_status = raw_refund_status
            if isinstance(raw_offset, int) and not isinstance(raw_offset, bool):
                next_offset = max(0, min(int(local["amount_cents"]), raw_offset))
            local_has_confirmed_refund = refund_status in {"confirmed", "partial"} or refund_offset > 0
            remote_has_confirmed_refund = next_status in {"confirmed", "partial"} or next_offset > 0
            allow_refund_merge = has_refund_ts or (not local_has_confirmed_refund and remote_has_confirmed_refund)
            if allow_refund_merge and (next_status != refund_status or next_offset != refund_offset):
                refund_status = next_status
                refund_offset = next_offset
                new_refund_ts = remote_refund_ts
                changed = True

        # 4. Soft-delete field group
        # Legacy files without deleted_updated_at only propagate explicit deleted=True when newer.
        del_compare_local = local_del_ts if has_del_ts else _max_iso(local_del_ts, local["updated_at"])
        if _is_later(remote_del_ts, del_compare_local):
            next_deleted = 1 if bool(item.get("deleted")) else 0
            allow_del_merge = has_del_ts or (next_deleted == 1 and deleted_flag == 0)
            if allow_del_merge and next_deleted != deleted_flag:
                deleted_flag = next_deleted
                new_del_ts = remote_del_ts
                changed = True

        if not changed:
            continue

        new_updated_at = _max_iso(
            local["updated_at"],
            new_cat_ts,
            new_note_ts,
            new_refund_ts,
            new_del_ts,
        )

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
                category_updated_at = ?,
                note_updated_at = ?,
                refund_updated_at = ?,
                deleted_updated_at = ?,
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
                deleted_flag,
                new_cat_ts,
                new_note_ts,
                new_refund_ts,
                new_del_ts,
                new_updated_at,
                int(local["id"]),
            ),
        )
        merged += 1
        if deleted_flag:
            deleted_count += 1

    return {
        "exists": True,
        "merged": merged,
        "deleted": deleted_count,
        "corrupt_rebuilt": False,
        "remote_exported_at": raw.get("exported_at"),
    }


def build_sync_snapshot(conn: sqlite3.Connection) -> dict:
    """Serialize the full ledger (including soft-delete tombstones & per-field timestamps)."""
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
                "category_updated_at": _local_col(row, "category_updated_at"),
                "note_updated_at": _local_col(row, "note_updated_at"),
                "refund_updated_at": _local_col(row, "refund_updated_at"),
                "deleted_updated_at": _local_col(row, "deleted_updated_at"),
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
    """Merge newer iPhone edits first (self-healing if corrupt), then atomically write."""
    dest = target_path if target_path is not None else default_icloud_sync_path()
    if target_path is None and not icloud_drive_available():
        raise SyncError(
            "本机未找到 iCloud Drive 目录（~/Library/Mobile Documents/com~apple~CloudDocs）。"
            "请先在「系统设置 → Apple 账户 → iCloud」中开启 iCloud 云盘，或使用「下载同步 JSON」手动拷贝。"
        )

    merge_info = {"merged": 0, "deleted": 0, "corrupt_rebuilt": False}
    if dest.is_file():
        merge_info = merge_sync_snapshot(conn, dest)

    snapshot = _atomic_write_snapshot(conn, dest)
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
        "corrupt_rebuilt": merge_info["corrupt_rebuilt"],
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
