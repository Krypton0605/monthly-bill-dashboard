-- Local ledger for the month-end workstation.
-- Later steps (refund confirmation, review, IMAP) should extend these tables,
-- not replace them. 未分类 is the absence of a category, not a stored value.

-- version stays 1 in this file. app.db advances it after one-time data fixes.
-- ON CONFLICT DO NOTHING keeps a database that has already moved past 1.
CREATE TABLE IF NOT EXISTS schema_meta (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    version INTEGER NOT NULL
);

INSERT INTO schema_meta (id, version) VALUES (1, 1)
ON CONFLICT(id) DO NOTHING;

CREATE TABLE IF NOT EXISTS import_batches (
    id INTEGER PRIMARY KEY,
    platform TEXT NOT NULL,
    layout TEXT NOT NULL,
    filename TEXT NOT NULL,
    file_sha256 TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'upload',
    source_ref TEXT,
    imported_at TEXT NOT NULL,
    parsed_count INTEGER NOT NULL,
    inserted_count INTEGER NOT NULL,
    duplicate_count INTEGER NOT NULL,
    cross_platform_flags INTEGER NOT NULL DEFAULT 0,
    period_start TEXT,
    period_end TEXT,
    note TEXT
);

CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY,
    platform TEXT NOT NULL,
    order_id TEXT NOT NULL DEFAULT '',
    merchant_order_id TEXT NOT NULL DEFAULT '',
    transacted_at TEXT NOT NULL,
    merchant TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    amount_cents INTEGER NOT NULL,
    direction TEXT NOT NULL CHECK (direction IN ('out', 'in', 'neutral')),
    payment_method TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '',
    tx_type TEXT NOT NULL DEFAULT '',
    platform_category TEXT NOT NULL DEFAULT '',
    counterparty_account TEXT NOT NULL DEFAULT '',
    remark TEXT NOT NULL DEFAULT '',
    user_note TEXT NOT NULL DEFAULT '',
    fund_status TEXT NOT NULL DEFAULT '',
    refunded_amount_cents INTEGER,
    service_fee_cents INTEGER,
    raw_category TEXT,
    raw_subcategory TEXT,
    suggested_category TEXT,
    suggested_subcategory TEXT,
    confirmed_category TEXT,
    confirmed_subcategory TEXT,
    suggested_income_bucket TEXT,
    confirmed_income_bucket TEXT,
    refund_candidate INTEGER NOT NULL DEFAULT 0 CHECK (refund_candidate IN (0, 1)),
    refund_match_status TEXT NOT NULL DEFAULT 'none'
        CHECK (refund_match_status IN ('none', 'suspected', 'confirmed', 'rejected', 'partial')),
    refund_match_tx_id INTEGER,
    refund_match_method TEXT,
    paired_order_id TEXT,
    suggestion_confidence REAL NOT NULL DEFAULT 0,
    refund_offset_cents INTEGER NOT NULL DEFAULT 0,
    import_batch_id INTEGER NOT NULL REFERENCES import_batches(id),
    dedup_fingerprint TEXT NOT NULL UNIQUE,
    source_row INTEGER,
    deleted INTEGER NOT NULL DEFAULT 0 CHECK (deleted IN (0, 1)),
    category_updated_at TEXT NOT NULL DEFAULT '',
    note_updated_at TEXT NOT NULL DEFAULT '',
    refund_updated_at TEXT NOT NULL DEFAULT '',
    deleted_updated_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CHECK (suggested_category IS NULL OR suggested_category IN ('衣', '食', '住', '行', '其他')),
    CHECK (confirmed_category IS NULL OR confirmed_category IN ('衣', '食', '住', '行', '其他')),
    CHECK (
        suggested_subcategory IS NULL
        OR length(trim(suggested_subcategory)) > 0
    ),
    CHECK (
        confirmed_subcategory IS NULL
        OR length(trim(confirmed_subcategory)) > 0
    ),
    CHECK (
        suggested_income_bucket IS NULL
        OR suggested_income_bucket IN ('待定', '人情往来', '退款或AA冲减', '外快', '生活费', '余额宝收入', '内部转账/还款', '其他')
    ),
    CHECK (
        confirmed_income_bucket IS NULL
        OR confirmed_income_bucket IN ('待定', '人情往来', '退款或AA冲减', '外快', '生活费', '余额宝收入', '内部转账/还款', '其他')
    )
);

CREATE INDEX IF NOT EXISTS idx_tx_time ON transactions(transacted_at);
CREATE INDEX IF NOT EXISTS idx_tx_match
    ON transactions(platform, direction, amount_cents, transacted_at);
CREATE INDEX IF NOT EXISTS idx_tx_batch ON transactions(import_batch_id);

CREATE TABLE IF NOT EXISTS suspected_duplicates (
    id INTEGER PRIMARY KEY,
    tx_id_a INTEGER NOT NULL REFERENCES transactions(id),
    tx_id_b INTEGER NOT NULL REFERENCES transactions(id),
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'same', 'different')),
    created_at TEXT NOT NULL,
    CHECK (tx_id_a < tx_id_b),
    UNIQUE (tx_id_a, tx_id_b)
);

CREATE TABLE IF NOT EXISTS merchant_rules (
    id INTEGER PRIMARY KEY,
    pattern TEXT NOT NULL,
    match_type TEXT NOT NULL CHECK (match_type IN ('contains', 'exact', 'merchant_exact', 'merchant_contains')),
    category TEXT NOT NULL CHECK (category IN ('衣', '食', '住', '行', '其他')),
    subcategory TEXT NOT NULL CHECK (length(trim(subcategory)) > 0),
    platform TEXT,
    priority INTEGER NOT NULL,
    source TEXT NOT NULL CHECK (source IN ('builtin', 'user')),
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    created_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_rules_unique
    ON merchant_rules(pattern, match_type, ifnull(platform, ''), source);

CREATE TABLE IF NOT EXISTS counterparty_whitelist (
    id INTEGER PRIMARY KEY,
    counterparty TEXT NOT NULL,
    platform TEXT,
    income_bucket TEXT NOT NULL CHECK (
        income_bucket IN ('待定', '人情往来', '退款或AA冲减', '外快', '生活费', '余额宝收入', '内部转账/还款', '其他')
    ),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_whitelist_unique
    ON counterparty_whitelist(counterparty, ifnull(platform, ''));

CREATE TABLE IF NOT EXISTS refund_links (
    id INTEGER PRIMARY KEY,
    original_tx_id INTEGER NOT NULL REFERENCES transactions(id),
    refund_tx_id INTEGER NOT NULL REFERENCES transactions(id),
    status TEXT NOT NULL DEFAULT 'suspected'
        CHECK (status IN ('suspected', 'confirmed', 'partial', 'rejected')),
    method TEXT NOT NULL,
    offset_cents INTEGER,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (original_tx_id, refund_tx_id)
);

CREATE INDEX IF NOT EXISTS idx_refund_status ON refund_links(status);

CREATE TABLE IF NOT EXISTS mailbox_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    host TEXT NOT NULL DEFAULT '',
    port INTEGER NOT NULL DEFAULT 993,
    security TEXT NOT NULL DEFAULT 'ssl',
    username TEXT NOT NULL DEFAULT '',
    -- stored-in-mailbox-secret means the code is in mailbox-secret beside the database.
    secret TEXT NOT NULL DEFAULT '',
    folder TEXT NOT NULL DEFAULT 'INBOX',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS mail_imports (
    id INTEGER PRIMARY KEY,
    message_id TEXT NOT NULL DEFAULT '',
    uid TEXT NOT NULL DEFAULT '',
    subject TEXT NOT NULL DEFAULT '',
    from_addr TEXT NOT NULL DEFAULT '',
    received_at TEXT NOT NULL DEFAULT '',
    filename TEXT NOT NULL,
    stored_path TEXT NOT NULL,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending',
    platform_guess TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE (message_id, filename)
);
