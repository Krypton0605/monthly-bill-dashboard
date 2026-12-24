"""Export scope tests: month summary, current filter, and custom range (fixtures only)."""

import io
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app.main import create_app

ROOT = Path(__file__).resolve().parents[1]
WECHAT = ROOT / "fixtures" / "wechat_2026-12_demo.xlsx"


def _upload(client, path: Path) -> None:
    resp = client.post("/api/import", files={"file": (path.name, path.read_bytes())})
    assert resp.status_code == 200, resp.text


def test_export_three_scopes_markdown_and_excel(tmp_path):
    app = create_app(tmp_path / "export_scopes.sqlite")
    with TestClient(app) as client:
        _upload(client, WECHAT)
        conn = sqlite3.connect(app.state.db_path)
        batch_id = conn.execute("SELECT id FROM import_batches LIMIT 1").fetchone()[0]
        now = "2026-12-28T00:00:00Z"

        def insert_tx(ts, merchant, desc, amount, direction, status="支付成功", offset=0, match_status="none", note="", fp=""):
            conn.execute(
                """
                INSERT INTO transactions (
                    platform, transacted_at, merchant, description, amount_cents, direction,
                    status, refund_offset_cents, refund_match_status, user_note,
                    import_batch_id, dedup_fingerprint, created_at, updated_at
                ) VALUES ('alipay', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (ts, merchant, desc, amount, direction, status, offset, match_status, note, batch_id, fp, now, now),
            )

        # Custom range 2026-12-28..2026-12-29:
        # 1) 204.00 expense with 200.00 partial refund -> net 4.00
        insert_tx("2026-12-28 08:00:00", "中铁网络", "火车票", 20400, "out", offset=20000, match_status="partial", note="改签差额", fp="fp-e-1")
        # 2) 200.00 confirmed-offset refund -> excluded from income total, kept in detail
        insert_tx("2026-12-28 09:00:00", "中铁网络", "退票款", 20000, "in", match_status="partial", fp="fp-e-2")
        # 3) 99.00 failed expense -> excluded from totals, kept in detail with 未计入
        insert_tx("2026-12-29 10:00:00", "失败商店", "未付款单", 9900, "out", status="交易关闭", fp="fp-e-3")
        # 4) 30.00 normal income
        insert_tx("2026-12-29 12:00:00", "朋友", "回款", 3000, "in", fp="fp-e-4")
        conn.commit()
        conn.close()

        # 1. Month summary scope (unchanged existing endpoints)
        month_md = client.get("/api/export/markdown", params={"month": "2026-12"})
        assert month_md.status_code == 200
        assert "2026年12月账单整理" in month_md.text
        assert "支出净额：" in month_md.text

        month_xlsx = client.get("/api/export/excel", params={"month": "2026-12"})
        assert month_xlsx.status_code == 200
        wb_month = load_workbook(io.BytesIO(month_xlsx.content))
        assert {"每日", "分类", "外快", "余额宝收入", "说明"}.issubset(set(wb_month.sheetnames))

        # 2. Current filter scope (direction=out only)
        filter_md = client.get(
            "/api/export/range/markdown",
            params={"start": "2026-12-28", "end": "2026-12-29", "direction": "out"},
        )
        assert filter_md.status_code == 200
        assert "明细笔数：2 笔" in filter_md.text
        assert "支出净额（已扣确认退款，不含失败/关闭单）：4.00 元" in filter_md.text
        assert "支出原始合计（不含失败/关闭单）：204.00 元" in filter_md.text
        assert "未计入" in filter_md.text
        assert "退款 ¥200.00" in filter_md.text
        assert "改签差额" in filter_md.text
        assert "退票款" not in filter_md.text

        # 3. Custom range scope (direction=all) - Markdown & Excel
        custom_md = client.get(
            "/api/export/range/markdown",
            params={"start": "2026-12-28", "end": "2026-12-29", "direction": "all"},
        )
        assert custom_md.status_code == 200
        assert "明细笔数：4 笔" in custom_md.text
        assert "支出净额（已扣确认退款，不含失败/关闭单）：4.00 元" in custom_md.text
        assert "收入合计（不含已冲减退款）：30.00 元" in custom_md.text
        assert "退款 / 已冲减" in custom_md.text
        assert "200.00" in custom_md.text

        custom_xlsx = client.get(
            "/api/export/range/excel",
            params={"start": "2026-12-28", "end": "2026-12-29", "direction": "all"},
        )
        assert custom_xlsx.status_code == 200
        wb_custom = load_workbook(io.BytesIO(custom_xlsx.content))
        assert wb_custom.sheetnames == ["汇总", "明细"]
        summary_rows = {row[0]: row[1] for row in wb_custom["汇总"].iter_rows(values_only=True)}
        assert summary_rows["支出净额（元）"] == "4.00"
        assert summary_rows["支出原始合计（元）"] == "204.00"
        assert summary_rows["收入合计（元）"] == "30.00"
        detail_rows = list(wb_custom["明细"].iter_rows(values_only=True))
        assert len(detail_rows) == 5  # header + 4 rows

        # Invalid range returns 400
        bad = client.get(
            "/api/export/range/markdown",
            params={"start": "2026-12-30", "end": "2026-12-28"},
        )
        assert bad.status_code == 400
