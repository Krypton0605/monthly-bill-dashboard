"""SQLite helpers. The database file stays on this machine."""

from __future__ import annotations

import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from app.categorize import merchant_matches, suggest
from app.constants import BUILTIN_RULES, INCOME_BUCKETS, OBSOLETE_SUBCATEGORIES, SUB_TO_MAJOR

SCHEMA_PATH = Path(__file__).with_name("schema.sql")
ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "data" / "workbench.sqlite"

_NEW_INCOME_IN = "IN (" + ", ".join(f"'{bucket}'" for bucket in INCOME_BUCKETS) + ")"
_INCOME_TABLES = ("transactions", "counterparty_whitelist")
# Older CHECK lists we know how to widen. Newest target always comes from INCOME_BUCKETS.
_KNOWN_INCOME_CLAUSES = (
    "IN ('待定', '人情往来', '退款或AA冲减', '外快', '内部转账/还款')",
    "IN ('待定', '人情往来', '退款或AA冲减', '外快', '生活费', '内部转账/还款')",
    "IN ('待定', '人情往来', '退款或AA冲减', '外快', '生活费', '余额宝收入', '内部转账/还款')",
)

_OLD_SUBCATEGORY_IN = """IN (
            '早餐', '午餐', '晚餐', '水果', '零食', '餐饮其他', '日用', '服饰',
            '住房', '交通', '医疗', '学习', '数码', '其他'
        )"""
_NEW_SUBCATEGORY_IN = """IN (
            '服饰', '早餐', '午餐', '晚餐', '水果', '零食', '水', '餐饮其他',
            '日用', '住房', '水费', '地铁', '火车', '打车', '医疗', '学习', '数码', '其他'
        )"""
_SUBCATEGORY_TABLES = ("transactions", "merchant_rules")
_SUBCATEGORY_TARGET_MARKER = "'地铁'"
_OLD_MATCH_TYPE_CHECK = "CHECK (match_type IN ('contains', 'exact'))"
_NEW_MATCH_TYPE_CHECK = "CHECK (match_type IN ('contains', 'exact', 'merchant_exact', 'merchant_contains'))"
_MATCH_TYPE_TARGET_MARKER = "merchant_exact"
_MERCHANT_CATEGORY_BACKFILL = (
    ("上海公共交通卡股份有限公司", "merchant_exact", "行", "地铁"),
    ("高德打车", "merchant_contains", "行", "打车"),
    ("中国移动", "merchant_contains", "其他", "话费"),
)
# 2：余额宝收入、住/水费 这两次数据订正只在旧约束升级时跑一遍。
# 已经是当前表结构的库直接记到这个版本，重启不再改写用户确认过的结果。
DATA_MIGRATION_VERSION = 2


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init_db(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        _migrate_existing_constraints(path)
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    with session(path) as conn:
        conn.executescript(schema)
        _migrate(conn)
        if _schema_version(conn) < DATA_MIGRATION_VERSION:
            # 旧库的数据订正在 _migrate_existing_constraints 里、且只在约束真的变了时做。
            # 这里只把版本抬上去，避免下一次启动再改确认结果。
            _set_schema_version(conn, DATA_MIGRATION_VERSION)
        _refresh_builtin_rules(conn)
        _seed_rules(conn)
        _backfill_merchant_categories(conn)
        _backfill_category_suggestions(conn)


def _migrate(conn: sqlite3.Connection) -> None:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(transactions)")}
    if "suggestion_confidence" not in columns:
        conn.execute("ALTER TABLE transactions ADD COLUMN suggestion_confidence REAL NOT NULL DEFAULT 0")
    if "refund_offset_cents" not in columns:
        conn.execute("ALTER TABLE transactions ADD COLUMN refund_offset_cents INTEGER NOT NULL DEFAULT 0")
    if "user_note" not in columns:
        conn.execute("ALTER TABLE transactions ADD COLUMN user_note TEXT NOT NULL DEFAULT ''")
    if "deleted" not in columns:
        conn.execute("ALTER TABLE transactions ADD COLUMN deleted INTEGER NOT NULL DEFAULT 0")
    for col in ("category_updated_at", "note_updated_at", "refund_updated_at", "deleted_updated_at"):
        if col not in columns:
            conn.execute(f"ALTER TABLE transactions ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")


def _migrate_existing_constraints(path: Path) -> None:
    """Widen CHECKs and clean obsolete taxonomy before the new schema is enforced."""
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("BEGIN")
        try:
            _cleanup_obsolete_taxonomy(conn)
            income_widened = _widen_income_on(conn)
            subcategory_changed = _widen_subcategories_on(conn)
            subcategory_changed = _relax_subcategory_checks_on(conn) or subcategory_changed
            match_type_widened = _widen_rule_match_types_on(conn)
            # 只在这次真的从旧 CHECK 升上来时订正历史数据。当前库每次启动都再跑一遍，
            # 会把用户后来改回的「住房」或「内部转账/还款」盖掉。
            if _schema_version(conn) < DATA_MIGRATION_VERSION:
                if subcategory_changed:
                    _remap_clear_water_fee(conn)
                if income_widened:
                    _backfill_yuebao_income(conn)
            if income_widened or subcategory_changed or match_type_widened:
                violations = list(conn.execute("PRAGMA foreign_key_check"))
                if violations:
                    raise RuntimeError(f"迁移后外键检查失败：{violations!r}")
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    finally:
        conn.close()


def _cleanup_obsolete_taxonomy(conn: sqlite3.Connection) -> None:
    """Clear only retired subcategories such as 交通. Custom typed 小类 must survive restart."""
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "transactions" not in tables:
        return
    now = utc_now()
    obsolete = list(OBSOLETE_SUBCATEGORIES)
    placeholders = ", ".join("?" for _ in obsolete)

    has_obsolete_tx = conn.execute(
        f"""
        SELECT 1 FROM transactions
        WHERE confirmed_subcategory IN ({placeholders})
           OR suggested_subcategory IN ({placeholders})
           OR (confirmed_category IS NOT NULL AND confirmed_subcategory IS NULL)
        LIMIT 1
        """,
        (*obsolete, *obsolete),
    ).fetchone()
    if has_obsolete_tx:
        conn.execute(
            f"""
            UPDATE transactions
            SET confirmed_category = NULL,
                confirmed_subcategory = NULL,
                updated_at = ?
            WHERE confirmed_subcategory IN ({placeholders})
            """,
            (now, *obsolete),
        )
        conn.execute(
            f"""
            UPDATE transactions
            SET suggested_category = NULL,
                suggested_subcategory = NULL,
                suggestion_confidence = 0,
                updated_at = ?
            WHERE suggested_subcategory IN ({placeholders})
            """,
            (now, *obsolete),
        )
        # confirmed major with no subcategory should not linger as half-confirmed
        conn.execute(
            """
            UPDATE transactions
            SET confirmed_category = NULL,
                confirmed_subcategory = NULL,
                updated_at = ?
            WHERE confirmed_category IS NOT NULL
              AND confirmed_subcategory IS NULL
            """,
            (now,),
        )

    if "merchant_rules" in tables:
        has_obsolete_rule = conn.execute(
            f"SELECT 1 FROM merchant_rules WHERE subcategory IN ({placeholders}) LIMIT 1",
            obsolete,
        ).fetchone()
        if has_obsolete_rule:
            conn.execute(
                f"""
                DELETE FROM merchant_rules
                WHERE subcategory IN ({placeholders})
                """,
                obsolete,
            )


def _schema_version(conn: sqlite3.Connection) -> int:
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "schema_meta" not in tables:
        return 0
    row = conn.execute("SELECT version FROM schema_meta WHERE id = 1").fetchone()
    if row is None:
        return 0
    return int(row[0])


def _set_schema_version(conn: sqlite3.Connection, version: int) -> None:
    conn.execute(
        """
        INSERT INTO schema_meta (id, version) VALUES (1, ?)
        ON CONFLICT(id) DO UPDATE SET version = excluded.version
        """,
        (version,),
    )


def _remap_clear_water_fee(conn: sqlite3.Connection) -> None:
    """One-time: 住/住房 that clearly say 水费 become 住/水费. 房租等不动。"""
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "transactions" not in tables:
        return
    now = utc_now()
    conn.execute(
        """
        UPDATE transactions
        SET confirmed_category = '住',
            confirmed_subcategory = '水费',
            suggested_category = '住',
            suggested_subcategory = '水费',
            updated_at = ?
        WHERE confirmed_category = '住'
          AND confirmed_subcategory = '住房'
          AND (
            instr(ifnull(merchant, ''), '水费') > 0
            OR instr(ifnull(description, ''), '水费') > 0
            OR instr(ifnull(remark, ''), '水费') > 0
          )
        """,
        (now,),
    )
    conn.execute(
        """
        UPDATE transactions
        SET suggested_category = '住',
            suggested_subcategory = '水费',
            updated_at = ?
        WHERE suggested_category = '住'
          AND suggested_subcategory = '住房'
          AND confirmed_subcategory IS NULL
          AND (
            instr(ifnull(merchant, ''), '水费') > 0
            OR instr(ifnull(description, ''), '水费') > 0
            OR instr(ifnull(remark, ''), '水费') > 0
          )
        """,
        (now,),
    )


def _widen_income_on(conn: sqlite3.Connection) -> bool:
    tables = {
        row["name"]: row["sql"] or ""
        for row in conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='table' AND name IN (?, ?)",
            _INCOME_TABLES,
        )
    }
    if not tables:
        return False
    pending = [
        name
        for name in _INCOME_TABLES
        if name in tables and _NEW_INCOME_IN not in tables[name]
    ]
    if not pending:
        return False
    for name in pending:
        sql = tables[name]
        matched = next((clause for clause in _KNOWN_INCOME_CLAUSES if clause in sql), None)
        if matched is None:
            raise RuntimeError(f"无法安全扩展 {name} 的收入分类约束，建表语句与预期不符。")
        _rebuild_table(conn, name, sql.replace(matched, _NEW_INCOME_IN))
        # refresh cached sql for later subcategory pass on the same connection
        tables[name] = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
            (name,),
        ).fetchone()[0]
    return True


def _widen_subcategories_on(conn: sqlite3.Connection) -> bool:
    tables = {
        row["name"]: row["sql"] or ""
        for row in conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='table' AND name IN (?, ?)",
            _SUBCATEGORY_TABLES,
        )
    }
    if not tables:
        return False
    pending = [
        name
        for name in _SUBCATEGORY_TABLES
        if name in tables
        and _SUBCATEGORY_TARGET_MARKER not in (tables[name] or "")
        and "length(trim(" not in (tables[name] or "")
    ]
    if not pending:
        return False
    for name in pending:
        sql = tables[name]
        if _OLD_SUBCATEGORY_IN not in sql:
            raise RuntimeError(f"无法安全扩展 {name} 的衣食住行小类约束，建表语句与预期不符。")
        _rebuild_table(conn, name, sql.replace(_OLD_SUBCATEGORY_IN, _NEW_SUBCATEGORY_IN))
    return True


def _relax_subcategory_checks_on(conn: sqlite3.Connection) -> bool:
    """Allow typed custom 小类. Preset names stay validated in application code."""
    tables = {
        row["name"]: row["sql"] or ""
        for row in conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='table' AND name IN (?, ?)",
            _SUBCATEGORY_TABLES,
        )
    }
    replacements = (
        ("suggested_subcategory IN " + _NEW_SUBCATEGORY_IN[3:], "length(trim(suggested_subcategory)) > 0"),
        ("confirmed_subcategory IN " + _NEW_SUBCATEGORY_IN[3:], "length(trim(confirmed_subcategory)) > 0"),
        ("subcategory IN " + _NEW_SUBCATEGORY_IN[3:], "length(trim(subcategory)) > 0"),
        ("suggested_subcategory IN " + _OLD_SUBCATEGORY_IN[3:], "length(trim(suggested_subcategory)) > 0"),
        ("confirmed_subcategory IN " + _OLD_SUBCATEGORY_IN[3:], "length(trim(confirmed_subcategory)) > 0"),
        ("subcategory IN " + _OLD_SUBCATEGORY_IN[3:], "length(trim(subcategory)) > 0"),
    )
    changed = False
    for name, sql in tables.items():
        revised = sql
        for old_clause, new_clause in replacements:
            revised = revised.replace(old_clause, new_clause)
        if revised != sql:
            _rebuild_table(conn, name, revised)
            changed = True
    return changed


def _widen_rule_match_types_on(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='merchant_rules'"
    ).fetchone()
    if row is None or not row[0]:
        return False
    sql = row[0]
    if _MATCH_TYPE_TARGET_MARKER in sql:
        return False
    if _OLD_MATCH_TYPE_CHECK not in sql:
        raise RuntimeError("无法安全扩展 merchant_rules 的匹配方式约束，建表语句与预期不符。")
    _rebuild_table(conn, "merchant_rules", sql.replace(_OLD_MATCH_TYPE_CHECK, _NEW_MATCH_TYPE_CHECK))
    return True


def _rebuild_table(conn: sqlite3.Connection, name: str, create_sql: str) -> None:
    tmp = f"{name}__migrating"
    new_sql = _rename_create_table(create_sql, name, tmp)
    indexes = list(
        conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL",
            (name,),
        )
    )
    count_before = conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
    conn.execute(new_sql)
    columns = [row[1] for row in conn.execute(f'PRAGMA table_info("{name}")')]
    cols = ", ".join(f'"{column}"' for column in columns)
    conn.execute(f'INSERT INTO "{tmp}" ({cols}) SELECT {cols} FROM "{name}"')
    conn.execute(f'DROP TABLE "{name}"')
    conn.execute(f'ALTER TABLE "{tmp}" RENAME TO "{name}"')
    for (index_sql,) in indexes:
        conn.execute(index_sql)
    count_after = conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
    if count_after != count_before:
        raise RuntimeError(f"{name} 迁移后记录数从 {count_before} 变成 {count_after}，已中止。")


def _backfill_yuebao_income(conn: sqlite3.Connection) -> None:
    """One-time: auto-confirm 余额宝收益 that predates the 余额宝收入 bucket."""
    now = utc_now()
    conn.execute(
        """
        UPDATE transactions
        SET confirmed_income_bucket = '余额宝收入',
            suggested_income_bucket = '余额宝收入',
            updated_at = ?
        WHERE direction = 'in'
          AND (
            instr(ifnull(merchant, ''), '余额宝') > 0
            OR instr(ifnull(description, ''), '余额宝') > 0
          )
          AND (
            confirmed_income_bucket IS NULL
            OR confirmed_income_bucket IN ('待定', '内部转账/还款')
          )
        """,
        (now,),
    )


def _rename_create_table(sql: str, old_name: str, new_name: str) -> str:
    pattern = rf'^CREATE\s+TABLE\s+(IF\s+NOT\s+EXISTS\s+)?["`]?{re.escape(old_name)}["`]?'
    revised, n = re.subn(pattern, f'CREATE TABLE "{new_name}"', sql, count=1, flags=re.IGNORECASE)
    if n != 1:
        raise RuntimeError(f"无法解析 {old_name} 的建表语句。")
    return revised


def _refresh_builtin_rules(conn: sqlite3.Connection) -> None:
    """Drop obsolete builtin keywords (公交/滴滴/交通等) so reseeding matches the new taxonomy."""
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "merchant_rules" not in tables:
        return
    conn.execute("DELETE FROM merchant_rules WHERE source = 'builtin'")


def _unpack_rule(rule: tuple) -> tuple[str, str, str, int, str]:
    if len(rule) == 5:
        pattern, category, subcategory, priority, match_type = rule
    else:
        pattern, category, subcategory, priority = rule
        match_type = "contains"
    return pattern, category, subcategory, int(priority), match_type


def _seed_rules(conn: sqlite3.Connection) -> None:
    now = utc_now()
    for rule in BUILTIN_RULES:
        pattern, category, subcategory, priority, match_type = _unpack_rule(rule)
        if SUB_TO_MAJOR[subcategory] != category:
            raise RuntimeError(f"规则不一致：{pattern} {category}/{subcategory}")
        if match_type not in {"contains", "exact", "merchant_exact", "merchant_contains"}:
            raise RuntimeError(f"不支持的规则匹配方式：{match_type}")
        conn.execute(
            """
            INSERT OR IGNORE INTO merchant_rules
                (pattern, match_type, category, subcategory, platform, priority, source, enabled, created_at)
            VALUES (?, ?, ?, ?, NULL, ?, 'builtin', 1, ?)
            """,
            (pattern, match_type, category, subcategory, priority, now),
        )


def _backfill_merchant_categories(conn: sqlite3.Connection) -> None:
    """Apply the two known merchant rules to existing spend, without overriding other confirmations."""
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "transactions" not in tables:
        return
    now = utc_now()
    rows = conn.execute(
        """
        SELECT id, merchant, description, remark, confirmed_category, confirmed_subcategory,
               suggested_category, suggested_subcategory
        FROM transactions
        WHERE direction = 'out'
          AND (
            instr(ifnull(merchant, ''), '上海公共交通卡股份有限公司') > 0
            OR instr(ifnull(merchant, ''), '高德打车') > 0
            OR instr(ifnull(merchant, ''), '中国移动') > 0
            OR instr(ifnull(description, ''), '中国移动') > 0
            OR instr(ifnull(remark, ''), '中国移动') > 0
          )
        """
    ).fetchall()
    for row in rows:
        target = None
        for pattern, match_type, category, subcategory in _MERCHANT_CATEGORY_BACKFILL:
            if pattern == "中国移动":
                blob = "\n".join((row["merchant"] or "", row["description"] or "", row["remark"] or ""))
                matched = "中国移动" in blob
            else:
                matched = merchant_matches(row["merchant"], pattern, match_type)
            if matched:
                target = (category, subcategory)
                break
        if target is None:
            continue
        category, subcategory = target
        confirmed = (row["confirmed_category"], row["confirmed_subcategory"])
        if confirmed[0] and confirmed != (category, subcategory):
            continue
        if confirmed == (category, subcategory) and (
            row["suggested_category"], row["suggested_subcategory"]
        ) == (category, subcategory):
            continue
        conn.execute(
            """
            UPDATE transactions
            SET suggested_category = ?,
                suggested_subcategory = ?,
                confirmed_category = ?,
                confirmed_subcategory = ?,
                suggestion_confidence = 0.95,
                updated_at = ?
            WHERE id = ?
            """,
            (category, subcategory, category, subcategory, now, row["id"]),
        )



def _backfill_category_suggestions(conn: sqlite3.Connection) -> None:
    """Recompute suggested categories for unconfirmed spend. Never touch confirmed rows."""
    from types import SimpleNamespace

    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "transactions" not in tables or "merchant_rules" not in tables:
        return
    now = utc_now()
    rules = conn.execute("SELECT * FROM merchant_rules WHERE enabled = 1").fetchall()
    rows = conn.execute(
        """
        SELECT id, platform, merchant, description, remark, tx_type, status, platform_category,
               fund_status, transacted_at, refunded_amount_cents, payment_method, amount_cents,
               order_id, merchant_order_id, counterparty_account, service_fee_cents, source_row,
               suggested_category, suggested_subcategory, suggestion_confidence
        FROM transactions
        WHERE direction = 'out' AND confirmed_category IS NULL
        """
    ).fetchall()
    for row in rows:
        tx = SimpleNamespace(
            platform=row["platform"],
            merchant=row["merchant"] or "",
            description=row["description"] or "",
            remark=row["remark"] or "",
            tx_type=row["tx_type"] or "",
            status=row["status"] or "",
            platform_category=row["platform_category"] or "",
            fund_status=row["fund_status"] or "",
            direction="out",
            transacted_at=row["transacted_at"],
            refunded_amount_cents=row["refunded_amount_cents"],
            payment_method=row["payment_method"] or "",
            amount_cents=row["amount_cents"],
            order_id=row["order_id"] or "",
            merchant_order_id=row["merchant_order_id"] or "",
            counterparty_account=row["counterparty_account"] or "",
            service_fee_cents=row["service_fee_cents"],
            source_row=row["source_row"] or 0,
        )
        suggestion = suggest(tx, rules)
        if (
            suggestion.category == row["suggested_category"]
            and suggestion.subcategory == row["suggested_subcategory"]
            and float(row["suggestion_confidence"] or 0) == float(suggestion.confidence or 0)
        ):
            continue
        conn.execute(
            """
            UPDATE transactions
            SET suggested_category = ?,
                suggested_subcategory = ?,
                suggestion_confidence = ?,
                updated_at = ?
            WHERE id = ? AND confirmed_category IS NULL
            """,
            (
                suggestion.category,
                suggestion.subcategory,
                suggestion.confidence,
                now,
                row["id"],
            ),
        )


@contextmanager
def session(path: Path):
    conn = connect(path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
