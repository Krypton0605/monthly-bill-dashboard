"""Generate synthetic iOS demo snapshot JSON strictly from fixtures/ files.

Never reads or touches real user data in data/ or ~/Library/Application Support.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.db import init_db, session
from app.icloud_sync import build_sync_snapshot
from app.importing import import_bytes
from app.refunds import confirm_full, list_cases
from app.reviews import confirm_category, confirm_income

FIXTURES = ROOT / "fixtures"
TARGET = (
    ROOT
    / "ios"
    / "BillWorkbenchMobile"
    / "BillWorkbenchMobile"
    / "Resources"
    / "demo_sync_snapshot.json"
)


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "demo.sqlite"
        init_db(db_path)

        for name in (
            "wechat_2026-12_demo.xlsx",
            "alipay_2026-12_demo.csv",
            "alipay_classic_2026-11_demo.csv",
        ):
            src = FIXTURES / name
            if src.is_file():
                import_bytes(db_path, name, src.read_bytes(), None)

        with session(db_path) as conn:
            # Confirm first refund pair in 2026-12 so demo shows refund offset behavior
            cases = list_cases(conn, "2026-12")
            for case in cases[:1]:
                if case.get("link_id"):
                    confirm_full(conn, case["link_id"])

            # Confirm suggested categories for most expenses so charts look rich,
            # while leaving a couple uncategorized to demonstrate 「未分类」.
            rows = conn.execute(
                """
                SELECT id, suggested_category, suggested_subcategory
                FROM transactions
                WHERE direction = 'out'
                  AND suggested_category IS NOT NULL
                  AND suggested_subcategory IS NOT NULL
                ORDER BY transacted_at
                """
            ).fetchall()
            for idx, row in enumerate(rows):
                if idx % 6 == 5:
                    continue
                try:
                    confirm_category(
                        conn,
                        int(row["id"]),
                        row["suggested_category"],
                        row["suggested_subcategory"],
                        remember=False,
                    )
                except Exception:
                    pass

            # Confirm first non-refund income row in 2026-12 as 外快
            inc_rows = conn.execute(
                """
                SELECT id FROM transactions
                WHERE direction = 'in'
                  AND refund_candidate = 0
                  AND refund_match_status = 'none'
                ORDER BY transacted_at
                """
            ).fetchall()
            if inc_rows:
                try:
                    confirm_income(
                        conn,
                        int(inc_rows[0]["id"]),
                        "外快",
                        whitelist=False,
                        user_note="示例外快收入",
                    )
                except Exception:
                    pass

            snapshot = build_sync_snapshot(conn)

        snapshot["source"] = "fixture-demo"
        TARGET.parent.mkdir(parents=True, exist_ok=True)
        TARGET.write_text(
            json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(
            f"Wrote {TARGET} ({snapshot['transaction_count']} synthetic fixture transactions, "
            f"months: {snapshot['available_months']})"
        )


if __name__ == "__main__":
    main()
