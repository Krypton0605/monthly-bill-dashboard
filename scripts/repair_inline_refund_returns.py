#!/usr/bin/env python3
"""Repair returns left unbound after an inline/status refund confirm.

Default is dry-run. The source database is never written: the script copies it
to a work file, checks the copy opens, then inspects or repairs the copy.

Output contains counts and feature counts only. It does not print merchants,
amounts, dates, names, or order numbers.

Feature A — confirmed_inline_unbound_return
  Inline confirm already deducted the expense, but the matching return is still
  an unmatched refund candidate. Restore by binding the return with
  covers_stated_refund, marking the return confirmed/partial like the expense,
  and bumping refund_updated_at. Do not deduct again.

Feature B — confirmed_inline_then_dismissed_return
  After A, the unmatched card was dismissed into income review. The return is
  rejected and counted as income even though the expense was already reduced.
  Restore the same way as A, and take the return back out of income.

Rollback: replace the work database with the untouched backup copy.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.db import utc_now  # noqa: E402
from app.refunds import (  # noqa: E402
    STATED_REFUND_NOTE,
    TRANSFER_METHOD,
    stated_cents,
    unique_return_for_confirm,
)

MAC_APP_DATA = Path.home() / "Library" / "Application Support" / "local.krypton.billworkbench"
ORDER_METHODS = {"order_id", "merchant_order"}
MERCHANT_METHODS = {"merchant_amount_window"}
TRANSFER_METHODS = {TRANSFER_METHOD}


def copy_sqlite(source: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest.unlink()
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    dst = sqlite3.connect(dest)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def table_counts(path: Path) -> dict[str, int]:
    conn = sqlite3.connect(path)
    try:
        conn.execute("SELECT 1 FROM transactions LIMIT 1")
        return {
            "transactions": int(conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]),
            "refund_links": int(conn.execute("SELECT COUNT(*) FROM refund_links").fetchone()[0]),
            "alive_transactions": int(
                conn.execute("SELECT COUNT(*) FROM transactions WHERE deleted = 0").fetchone()[0]
            ),
        }
    finally:
        conn.close()


def _connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def find_repairs(conn: sqlite3.Connection) -> tuple[list[tuple[str, sqlite3.Row, sqlite3.Row, str]], int]:
    repairs = []
    skipped_weak_rule = 0
    expenses = conn.execute(
        """
        SELECT * FROM transactions
        WHERE deleted = 0 AND direction = 'out'
          AND refund_match_method = 'inline_column'
          AND refund_match_status IN ('confirmed', 'partial')
          AND ifnull(refund_offset_cents, 0) > 0
        ORDER BY id
        """
    ).fetchall()
    claimed: set[int] = set()
    for expense in expenses:
        linked = conn.execute(
            """
            SELECT refund_tx_id FROM refund_links
            WHERE original_tx_id = ? AND status IN ('confirmed', 'partial')
            """,
            (int(expense["id"]),),
        ).fetchone()
        if linked is not None:
            continue
        stated = stated_cents(expense) or int(expense["refund_offset_cents"] or 0)
        refund, method = unique_return_for_confirm(conn, expense, stated)
        if refund is None or int(refund["id"]) in claimed:
            refund, method = _dismissed_return(conn, expense, stated, claimed)
        if refund is None:
            if old_weak_fallback_would_bind(conn, expense, stated, claimed):
                skipped_weak_rule += 1
            continue
        feature = (
            "confirmed_inline_then_dismissed_return"
            if refund["refund_match_status"] == "rejected" or not refund["refund_candidate"]
            else "confirmed_inline_unbound_return"
        )
        if feature == "confirmed_inline_unbound_return" and refund["refund_match_status"] in {
            "confirmed",
            "partial",
        }:
            continue
        if method_bucket(method) == "weak_rule":
            skipped_weak_rule += 1
            continue
        claimed.add(int(refund["id"]))
        repairs.append((feature, expense, refund, method))
    return repairs, skipped_weak_rule


def old_weak_fallback_would_bind(conn, expense, stated: int, claimed: set[int]) -> bool:
    """True when the removed unique-amount fallback would have bound this expense.

    That old rule bound a unique same-amount return even when the merchant was
    not close, no order id was shared, and the transfer score was below threshold.
    """
    from app.refunds import (
        TRANSFER_SCORE_THRESHOLD,
        Once,
        guess_returns,
        has_active_link,
        merchants_close,
        order_keys,
        rival_originals,
        transfer_score,
        tx,
    )

    guess = guess_returns(conn, expense, stated)
    rows = []
    for brief_row in guess.get("refund_returns") or []:
        row = tx(conn, int(brief_row["id"]))
        if row is None or int(row["id"]) in claimed or has_active_link(conn, int(row["id"])):
            continue
        rows.append(row)
    if len(rows) == 1:
        refund = rows[0]
        if order_keys(expense) & order_keys(refund):
            return False
        if merchants_close(expense["merchant"], refund["merchant"]):
            return False
        if transfer_score(expense, refund) >= TRANSFER_SCORE_THRESHOLD:
            return False
        return (
            not rival_originals(conn, expense, refund, stated)
            and len(Once(conn).window_returns(expense, stated, unbound_only=True)) == 1
        )

    hits = _dismissed_amount_hits(conn, expense, stated, claimed)
    if len(hits) != 1:
        return False
    refund = hits[0]
    if order_keys(expense) & order_keys(refund):
        return False
    if merchants_close(expense["merchant"], refund["merchant"]):
        return False
    if transfer_score(expense, refund) >= TRANSFER_SCORE_THRESHOLD:
        return False
    return True


def _dismissed_amount_hits(conn, expense, stated: int, claimed: set[int]) -> list[sqlite3.Row]:
    from app.refunds import TRANSFER_CLOCK_SKEW, WINDOW, parse_time

    start = parse_time(expense["transacted_at"]) - TRANSFER_CLOCK_SKEW
    end = parse_time(expense["transacted_at"]) + WINDOW
    hits = []
    for row in conn.execute(
        """
        SELECT * FROM transactions
        WHERE deleted = 0 AND direction = 'in' AND platform = ?
          AND amount_cents = ?
          AND (refund_match_status = 'rejected' OR refund_candidate = 0)
        """,
        (expense["platform"], stated),
    ):
        if int(row["id"]) in claimed:
            continue
        when = parse_time(row["transacted_at"])
        if when < start or when > end:
            continue
        blob = " ".join(str(row[k] or "") for k in ("status", "tx_type", "description", "merchant"))
        if "退款" not in blob:
            continue
        hits.append(row)
    return hits


def method_bucket(method: str | None) -> str:
    if method in ORDER_METHODS:
        return "order_id"
    if method in MERCHANT_METHODS:
        return "merchant_close"
    if method in TRANSFER_METHODS:
        return "transfer_score"
    return "weak_rule"


def method_counts(repairs: list[tuple[str, sqlite3.Row, sqlite3.Row, str]]) -> dict[str, int]:
    counts = {"order_id": 0, "merchant_close": 0, "transfer_score": 0, "weak_rule": 0}
    for _feature, _expense, _refund, method in repairs:
        counts[method_bucket(method)] += 1
    return counts


def _dismissed_return(conn, expense, stated: int, claimed: set[int]):
    """Match a dismissed return the live guesser may skip after candidate=0."""
    hits = _dismissed_amount_hits(conn, expense, stated, claimed)
    allowed = []
    for row in hits:
        method = allowed_repair_method(conn, expense, row)
        if method:
            allowed.append((row, method))
    if len(allowed) != 1:
        return None, ""
    return allowed[0]


def allowed_repair_method(conn, expense, refund) -> str:
    """Bind only by shared order, close merchant, or transfer score."""
    from app.refunds import (
        TRANSFER_METHOD,
        TRANSFER_SCORE_THRESHOLD,
        merchants_close,
        order_keys,
        rejected_originals,
        transfer_originals,
        transfer_score,
    )

    if order_keys(expense) & order_keys(refund):
        return "merchant_order" if (expense["merchant_order_id"] or "").strip() else "order_id"
    if merchants_close(expense["merchant"], refund["merchant"]):
        return "merchant_amount_window"
    if transfer_score(expense, refund) >= TRANSFER_SCORE_THRESHOLD:
        others = [
            row
            for row in transfer_originals(conn, refund, rejected_originals(conn, int(refund["id"])))
            if int(row["id"]) != int(expense["id"])
        ]
        if not others:
            return TRANSFER_METHOD
    return ""


def apply_repair(conn: sqlite3.Connection, expense: sqlite3.Row, refund: sqlite3.Row, method: str, now: str) -> int:
    status = expense["refund_match_status"]
    offset = int(expense["refund_offset_cents"] or 0)
    existing = conn.execute(
        "SELECT id, status FROM refund_links WHERE original_tx_id = ? AND refund_tx_id = ?",
        (int(expense["id"]), int(refund["id"])),
    ).fetchone()
    changed = 0
    if existing is None:
        conn.execute(
            """
            INSERT INTO refund_links (
                original_tx_id, refund_tx_id, status, method, offset_cents, note, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (int(expense["id"]), int(refund["id"]), status, method, offset, STATED_REFUND_NOTE, now, now),
        )
        changed += 1
    elif existing["status"] not in {"confirmed", "partial"}:
        conn.execute(
            """
            UPDATE refund_links
            SET status = ?, method = ?, offset_cents = ?, note = ?, updated_at = ?
            WHERE id = ?
            """,
            (status, method, offset, STATED_REFUND_NOTE, now, int(existing["id"])),
        )
        changed += 1
    before = (
        refund["refund_match_status"],
        int(refund["refund_candidate"] or 0),
        refund["refund_match_tx_id"],
        refund["refund_updated_at"],
    )
    conn.execute(
        """
        UPDATE transactions
        SET refund_match_status = ?, refund_match_tx_id = ?, refund_candidate = 1,
            refund_match_method = ?, refund_updated_at = ?, updated_at = ?
        WHERE id = ?
        """,
        (status, int(expense["id"]), method, now, now, int(refund["id"])),
    )
    conn.execute(
        """
        UPDATE transactions
        SET refund_match_tx_id = ?, refund_updated_at = ?, updated_at = ?
        WHERE id = ?
        """,
        (int(refund["id"]), now, now, int(expense["id"])),
    )
    after_row = conn.execute("SELECT * FROM transactions WHERE id = ?", (int(refund["id"]),)).fetchone()
    after = (
        after_row["refund_match_status"],
        int(after_row["refund_candidate"] or 0),
        after_row["refund_match_tx_id"],
        after_row["refund_updated_at"],
    )
    if before != after:
        changed += 1
    return 1 if changed else 0


def format_report(payload: dict) -> str:
    lines = [
        f"mode: {payload['mode']}",
        f"source_copied: {payload['source_copied']}",
        f"backup_open_ok: {payload['backup_open_ok']}",
        f"counts_match_source: {payload['counts_match_source']}",
        "counts:",
        f"  transactions: {payload['counts']['transactions']}",
        f"  alive_transactions: {payload['counts']['alive_transactions']}",
        f"  refund_links: {payload['counts']['refund_links']}",
        "features:",
        f"  confirmed_inline_unbound_return: {payload['features']['confirmed_inline_unbound_return']}",
        f"  confirmed_inline_then_dismissed_return: {payload['features']['confirmed_inline_then_dismissed_return']}",
        "methods:",
        f"  order_id: {payload['methods']['order_id']}",
        f"  merchant_close: {payload['methods']['merchant_close']}",
        f"  transfer_score: {payload['methods']['transfer_score']}",
        f"  weak_rule: {payload['methods']['weak_rule']}",
        f"skipped_weak_rule: {payload['skipped_weak_rule']}",
        f"would_bind: {payload['would_bind']}",
        f"changed: {payload['changed']}",
        f"work_db: {payload['work_db']}",
        f"backup_db: {payload['backup_db']}",
    ]
    return "\n".join(lines) + "\n"


def _resolved(path: Path) -> Path:
    return path.expanduser().resolve()


def _is_within(path: Path, root: Path) -> bool:
    try:
        _resolved(path).relative_to(_resolved(root))
        return True
    except ValueError:
        return False


def data_roots(source: Path) -> list[Path]:
    return [
        _resolved(source).parent,
        _resolved(MAC_APP_DATA),
        _resolved(ROOT / "data"),
    ]


def validate_repair_paths(source: Path, backup_dir: Path | None, backup_db: Path, work_db: Path) -> None:
    source_r = _resolved(source)
    repo_r = _resolved(ROOT)
    checks = [("work-db", work_db), ("backup-db", backup_db)]
    if backup_dir is not None:
        checks.append(("backup-dir", backup_dir))
    for label, path in checks:
        resolved = _resolved(path)
        if resolved == source_r:
            raise SystemExit(f"{label} must not equal the source database path")
        if resolved == repo_r or _is_within(resolved, repo_r):
            raise SystemExit(f"{label} must not be inside the repository")
        for root in data_roots(source):
            if resolved == root or _is_within(resolved, root):
                raise SystemExit(f"{label} must not be inside a data directory")


def run(db_path: Path, *, apply: bool, backup_dir: Path | None, work_db: Path | None) -> dict:
    if not db_path.is_file():
        raise SystemExit("database path is missing")
    backup_root = backup_dir or Path(tempfile.mkdtemp(prefix="bill-refund-repair-"))
    backup_db = backup_root / "ledger-backup.sqlite"
    work = work_db or (backup_root / "ledger-work.sqlite")
    validate_repair_paths(db_path, backup_dir if backup_dir is not None else backup_root, backup_db, work)
    backup_root.mkdir(parents=True, exist_ok=True)
    source_counts = table_counts(db_path)
    copy_sqlite(db_path, backup_db)
    backup_counts = table_counts(backup_db)
    copy_sqlite(backup_db, work)
    work_counts = table_counts(work)
    repairs_conn = _connect(work)
    try:
        repairs, skipped_weak_rule = find_repairs(repairs_conn)
        features = {
            "confirmed_inline_unbound_return": sum(1 for item in repairs if item[0] == "confirmed_inline_unbound_return"),
            "confirmed_inline_then_dismissed_return": sum(
                1 for item in repairs if item[0] == "confirmed_inline_then_dismissed_return"
            ),
        }
        changed = 0
        if apply:
            now = utc_now()
            for _feature, expense, refund, method in repairs:
                changed += apply_repair(repairs_conn, expense, refund, method, now)
            repairs_conn.commit()
            if apply:
                leftover, _skipped = find_repairs(repairs_conn)
                if leftover:
                    raise SystemExit("repair did not settle every identified row")
        payload = {
            "mode": "apply" if apply else "dry-run",
            "source_copied": "yes",
            "backup_open_ok": "yes" if backup_counts == source_counts else "no",
            "counts_match_source": "yes" if work_counts == source_counts else "no",
            "counts": table_counts(work) if apply else work_counts,
            "features": features,
            "methods": method_counts(repairs),
            "skipped_weak_rule": skipped_weak_rule,
            "would_bind": len(repairs),
            "changed": changed if apply else 0,
            "work_db": str(work),
            "backup_db": str(backup_db),
        }
    finally:
        repairs_conn.close()
    # Source must stay untouched.
    if table_counts(db_path) != source_counts:
        raise SystemExit("source database changed; aborting")
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Dry-run repair of unbound inline refund returns.")
    parser.add_argument("--db", required=True, help="Source SQLite path. Never written.")
    parser.add_argument("--apply", action="store_true", help="Write repairs to the work copy only.")
    parser.add_argument("--backup-dir", help="Directory outside the repo for backup and work copies.")
    parser.add_argument("--work-db", help="Optional work-copy path. Defaults under the backup directory.")
    args = parser.parse_args(argv)
    payload = run(
        Path(args.db).expanduser(),
        apply=args.apply,
        backup_dir=Path(args.backup_dir).expanduser() if args.backup_dir else None,
        work_db=Path(args.work_db).expanduser() if args.work_db else None,
    )
    sys.stdout.write(format_report(payload))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
