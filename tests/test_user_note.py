import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from app.db import init_db
from app.main import create_app

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"
WECHAT = FIXTURES / "wechat_2026-12_demo.xlsx"


def _upload(client, path: Path) -> None:
    resp = client.post(
        "/api/import",
        files={"file": (path.name, path.read_bytes())},
        data={"password": ""},
    )
    assert resp.status_code == 200, resp.text


def test_user_note_migration_adds_column_without_touching_remark(tmp_path):
    db_path = tmp_path / "legacy.sqlite"
    init_db(db_path)
    conn = sqlite3.connect(db_path)
    now = "2026-12-01T00:00:00Z"
    conn.execute(
        """
        INSERT INTO import_batches (
            platform, layout, filename, file_sha256, imported_at,
            parsed_count, inserted_count, duplicate_count
        ) VALUES ('wechat', 'excel', 'old.xlsx', 'sha', ?, 1, 1, 0)
        """,
        (now,),
    )
    batch_id = conn.execute("SELECT id FROM import_batches").fetchone()[0]
    conn.execute(
        """
        INSERT INTO transactions (
            platform, transacted_at, merchant, description, amount_cents, direction,
            remark, import_batch_id, dedup_fingerprint, created_at, updated_at
        ) VALUES ('wechat', '2026-12-01 12:00:00', '旧店', '午饭', 1800, 'out', '平台原始备注', ?, 'fp-old', ?, ?)
        """,
        (batch_id, now, now),
    )
    # Simulate a pre-user_note database by dropping user_note.
    conn.execute("ALTER TABLE transactions DROP COLUMN user_note")
    conn.commit()
    conn.close()

    # Running init_db twice must be idempotent.
    init_db(db_path)
    init_db(db_path)
    conn = sqlite3.connect(db_path)
    cols = {row[1] for row in conn.execute("PRAGMA table_info(transactions)")}
    assert "user_note" in cols
    row = conn.execute(
        "SELECT remark, user_note FROM transactions WHERE dedup_fingerprint = 'fp-old'"
    ).fetchone()
    assert row == ("平台原始备注", "")
    conn.close()


def test_user_note_save_edit_clear_on_income_and_expense(client):
    _upload(client, WECHAT)

    summary_before = client.get("/api/summary?month=2026-12").json()
    tx_in_before = client.get(
        "/api/transactions",
        params={"start": "2026-12-01", "end": "2026-12-31", "direction": "in"},
    ).json()
    tx_out_before = client.get(
        "/api/transactions",
        params={"start": "2026-12-01", "end": "2026-12-31", "direction": "out"},
    ).json()

    income_tx = tx_in_before["transactions"][0]
    expense_tx = tx_out_before["transactions"][0]
    orig_in_remark = income_tx["remark"]
    orig_out_remark = expense_tx["remark"]

    # Save notes on both income and expense.
    r1 = client.post("/api/transactions/note", json={"tx_id": income_tx["id"], "user_note": "  帮朋友代买回款  "})
    r2 = client.post("/api/transactions/note", json={"tx_id": expense_tx["id"], "user_note": "加班晚餐"})
    assert r1.status_code == 200 and r1.json() == {"ok": True, "user_note": "帮朋友代买回款"}
    assert r2.status_code == 200 and r2.json() == {"ok": True, "user_note": "加班晚餐"}

    # Fresh queries persist notes and leave remark, summary, category totals, and subtotals untouched.
    tx_in_after = client.get(
        "/api/transactions",
        params={"start": "2026-12-01", "end": "2026-12-31", "direction": "in"},
    ).json()
    tx_out_after = client.get(
        "/api/transactions",
        params={"start": "2026-12-01", "end": "2026-12-31", "direction": "out"},
    ).json()
    got_in = next(item for item in tx_in_after["transactions"] if item["id"] == income_tx["id"])
    got_out = next(item for item in tx_out_after["transactions"] if item["id"] == expense_tx["id"])
    assert got_in["user_note"] == "帮朋友代买回款"
    assert got_in["remark"] == orig_in_remark
    assert got_out["user_note"] == "加班晚餐"
    assert got_out["remark"] == orig_out_remark

    assert client.get("/api/summary?month=2026-12").json() == summary_before
    assert tx_in_after["in_cents"] == tx_in_before["in_cents"]
    assert tx_in_after["income_categories"] == tx_in_before["income_categories"]
    assert tx_out_after["out_cents"] == tx_out_before["out_cents"]
    assert tx_out_after["expense_categories"] == tx_out_before["expense_categories"]

    # Edit and clear.
    assert client.post("/api/transactions/note", json={"tx_id": income_tx["id"], "user_note": "已确认回款"}).status_code == 200
    assert client.post("/api/transactions/note", json={"tx_id": expense_tx["id"], "user_note": ""}).status_code == 200

    tx_all = client.get(
        "/api/transactions",
        params={"start": "2026-12-01", "end": "2026-12-31", "direction": "all"},
    ).json()["transactions"]
    assert next(item for item in tx_all if item["id"] == income_tx["id"])["user_note"] == "已确认回款"
    assert next(item for item in tx_all if item["id"] == expense_tx["id"])["user_note"] == ""


def test_user_note_validation_and_ui_hooks(tmp_path):
    app = create_app(tmp_path / "val.sqlite")
    with TestClient(app) as client:
        _upload(client, WECHAT)
        conn = sqlite3.connect(app.state.db_path)
        neutral_id = conn.execute("SELECT id FROM transactions WHERE direction = 'neutral' LIMIT 1").fetchone()[0]
        out_id = conn.execute("SELECT id FROM transactions WHERE direction = 'out' LIMIT 1").fetchone()[0]
        conn.close()

        assert client.post("/api/transactions/note", json={"tx_id": neutral_id, "user_note": "x"}).status_code == 400
        assert client.post("/api/transactions/note", json={"tx_id": 999999, "user_note": "x"}).status_code == 400
        assert client.post("/api/transactions/note", json={"tx_id": out_id, "user_note": "a" * 501}).status_code == 400

    html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    assert "styles.css?v=40" in html
    assert "app.js?v=43" in html
    assert "function rowNoteToggle(" in js
    assert "function rowNoteEditor(" in js
    assert "function saveRowNote(" in js
    assert "/api/transactions/note" in js
    assert "row-note-text" in js
    assert 'event.key === "Enter" && !event.isComposing' in js
