from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"
WECHAT = FIXTURES / "wechat_2026-12_demo.xlsx"
ALIPAY = FIXTURES / "alipay_2026-12_demo.csv"


def _upload(client, path: Path) -> None:
    resp = client.post(
        "/api/import",
        files={"file": (path.name, path.read_bytes())},
        data={"password": ""},
    )
    assert resp.status_code == 200, resp.text


def test_two_tab_layout_and_moved_exports():
    html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")

    # Top tabs and default visibility
    assert 'id="tab-overview"' in html and 'aria-selected="true"' in html
    assert 'id="tab-ledger"' in html and 'aria-selected="false"' in html
    assert 'id="overview-panel"' in html
    assert 'id="ledger-panel" role="tabpanel" aria-labelledby="tab-ledger" hidden' in html

    # Standalone 外快 / 余额宝收入 blocks removed
    assert 'id="side-list"' not in html
    assert 'id="yuebao-list"' not in html
    assert "function renderSide(" not in js
    assert "function renderYuebao(" not in js

    # Single export button + dialog with month/current/custom scopes (no side-by-side export links)
    income_section = html.split('id="income-category-panel"', 1)[1].split('id="expense-category-panel"', 1)[0]
    assert 'id="export-md"' not in income_section
    assert 'id="export-xlsx"' not in income_section
    assert 'id="export-md"' not in html
    assert 'id="export-xlsx"' not in html
    top_actions = html.split('class="top-actions"', 1)[1].split("</header>", 1)[0]
    assert 'id="import-link"' in top_actions
    assert 'id="export-btn"' in top_actions
    assert top_actions.index('id="import-link"') < top_actions.index('id="export-btn"')
    assert 'id="export-dialog"' in html
    for scope in ('value="month"', 'value="current"', 'value="custom"'):
        assert scope in html
    assert "function wireExportDialog(" in js
    assert "/api/export/range/" in js

    # Cross-month dialog fix, refund display rule (no showNet turning refunds to 0.00), awaited sync, month-dialog lock
    load_dialog_fn = js.split("async function loadDayDialog(", 1)[1].split("async function openDayDialog(", 1)[0]
    assert "await fetchMiniCalSummary(month)" in load_dialog_fn
    assert "showNet" not in js
    assert "退款 / 已冲减" in js
    assert "（已退款）" in js
    assert "（退款 ¥${yuan(tx.refund_offset_cents)}）" in js
    save_cat_fn = js.split("async function saveRowCategory(", 1)[1].split("function rowNoteEditor(", 1)[0]
    assert "miniCalMonth && miniCalMonth !== state.month" in save_cat_fn
    assert "await fetchMiniCalSummary(miniCalMonth)" in save_cat_fn
    assert "await syncMiniCalendarRange(start, end);" in js
    open_month_fn = js.split("function openMonthWheel(", 1)[1].split("function confirmMonthWheel(", 1)[0]
    assert 'document.body.classList.add("dialog-open")' in open_month_fn
    assert 'side: "这个月没有待确认的收入。"' in js
    assert "去待审核（" in js
    assert "前往导入页查看附件" in js

    # Compact date strip and always-visible mini calendar present inside ledger panel
    ledger_section = html.split('id="ledger-panel"', 1)[1].split("</main>", 1)[0]
    assert 'id="date-strip"' in ledger_section
    assert 'id="date-picker-toggle"' not in ledger_section
    assert 'id="date-clear-btn"' not in ledger_section
    assert 'id="date-strip-selected"' not in ledger_section
    assert 'id="mini-calendar-wrap" class="mini-calendar-wrap"' in ledger_section
    assert 'id="mini-calendar"' in ledger_section
    assert 'id="mini-cal-prev"' in ledger_section
    assert 'id="mini-cal-next"' in ledger_section
    assert "function monthsInRange(" in js
    assert "function syncMiniCalendarRange(" in js
    assert "function shiftMiniCalendar(" in js

    # Day detail dialog present and wired to mini-calendar click without changing filter
    assert 'id="day-dialog"' in html
    assert 'id="day-dialog-meta"' in html
    assert 'id="day-dialog-close"' in html
    assert "function openDayDialog(" in js
    assert "function loadDayDialog(" in js
    assert "function wireDayDialog(" in js

    # Mini calendar renders daily spending amounts and visual emphasis (no plain dot)
    mini_fn = js.split("function renderMiniCalendar(", 1)[1].split("let dayDialogDate", 1)[0]
    assert "day.spending_cents" in mini_fn
    assert "mini-spend" in mini_fn
    assert "spend-high" in mini_fn
    assert "openDayDialog(day.date)" in mini_fn
    assert "loadFilteredTransactions" not in mini_fn
    css = (ROOT / "app" / "static" / "styles.css").read_text(encoding="utf-8")
    assert ".mini-calendar .day.has-tx::after" not in css
    assert "body.dialog-open { overflow: hidden; }" in css
    # Structural check: the rule must be standalone (preceded by a closed rule),
    # not swallowed by a mangled selector fragment; braces must balance.
    assert ".mini-calendar .mini-calendar" not in css
    assert css.count("{") == css.count("}")
    css_lines = css.splitlines()
    dialog_idx = next(i for i, l in enumerate(css_lines) if l.startswith("body.dialog-open"))
    prev = [l for l in css_lines[:dialog_idx] if l.strip()][-1]
    assert prev.strip().endswith("}")
    assert "overscroll-behavior: contain;" in css
    assert 'classList.add("dialog-open")' in js
    assert 'classList.remove("dialog-open")' in js

    # Day click opens the day-detail modal in place (no tab switch, no filter change)
    # and non-persistence on refresh
    select_fn = js.split("async function selectDay(", 1)[1].split("\nfunction ", 1)[0]
    assert "openDayDialog(date)" in select_fn
    assert 'setHomeTab("ledger")' not in select_fn
    assert "loadFilteredTransactions()" not in select_fn
    assert "selectedDate" not in js
    assert "is-selected" not in css
    assert "localStorage" not in js
    assert "sessionStorage" not in js


def test_single_day_filter_matches_day_and_keeps_overview_unchanged(client):
    _upload(client, WECHAT)
    _upload(client, ALIPAY)

    summary_before = client.get("/api/summary?month=2026-12").json()
    single = client.get(
        "/api/transactions",
        params={"start": "2026-12-01", "end": "2026-12-01", "direction": "all"},
    )
    assert single.status_code == 200
    body = single.json()
    assert body["count"] > 0
    assert all(tx["transacted_at"].startswith("2026-12-01") for tx in body["transactions"])

    # Switching to income filter inside overview summary still keeps 外快 & 余额宝收入 buckets
    inc = client.get(
        "/api/transactions",
        params={"start": "2026-12-01", "end": "2026-12-31", "direction": "in"},
    ).json()
    keys = {item["key"] for item in inc["income_categories"]}
    assert "外快" in keys
    assert "余额宝收入" in keys

    # Overview summary stays completely unchanged
    assert client.get("/api/summary?month=2026-12").json() == summary_before
