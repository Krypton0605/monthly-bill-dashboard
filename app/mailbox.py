"""Read-only IMAP intake. Credentials stay in the local database."""

from __future__ import annotations

import email
import imaplib
import os
import re
import sqlite3
import uuid
from email.header import decode_header, make_header
from email.message import Message
from pathlib import Path

from app.db import utc_now
from app.refunds import ReviewError

ROOT = Path(__file__).resolve().parents[1]
MAIL_DIR_NAME = "mail"
_SECRET_MARKER = "stored-in-mailbox-secret"
_ALLOWED_SECURITY = {"ssl", "starttls"}
HINTS = ("微信", "支付宝", "账单", "交易流水", "微信支付", "alipay", "wechat")
ATTACHMENT_SUFFIXES = {".xlsx", ".xls", ".csv", ".zip"}


def get_settings(conn: sqlite3.Connection) -> dict:
    row = conn.execute("SELECT * FROM mailbox_settings WHERE id = 1").fetchone()
    if row is None:
        return {
            "host": "",
            "port": 993,
            "security": "ssl",
            "username": "",
            "has_secret": False,
            "folder": "INBOX",
        }
    secret = _load_secret(conn, row["secret"])
    return {
        "host": row["host"],
        "port": row["port"],
        "security": row["security"] if row["security"] in _ALLOWED_SECURITY else "ssl",
        "username": row["username"],
        "has_secret": bool(secret),
        "folder": row["folder"] or "INBOX",
    }


def save_settings(conn: sqlite3.Connection, payload: dict) -> dict:
    host = (payload.get("host") or "").strip()
    username = (payload.get("username") or "").strip()
    folder = (payload.get("folder") or "INBOX").strip() or "INBOX"
    security = payload.get("security") or "ssl"
    if security not in _ALLOWED_SECURITY:
        raise ReviewError("邮箱连接只支持 SSL 或 STARTTLS，避免授权码在网络上明文传输。")
    try:
        port = int(payload.get("port") or (993 if security == "ssl" else 143))
    except (TypeError, ValueError) as exc:
        raise ReviewError("端口要是数字。") from exc
    if port < 1 or port > 65535:
        raise ReviewError("端口不在可用范围内。")
    existing = conn.execute("SELECT secret FROM mailbox_settings WHERE id = 1").fetchone()
    secret = payload.get("secret")
    if secret is None or secret == "":
        secret = _load_secret(conn, existing["secret"]) if existing else ""
    secret = _store_secret(conn, str(secret))
    now = utc_now()
    if existing:
        conn.execute(
            """
            UPDATE mailbox_settings
            SET host = ?, port = ?, security = ?, username = ?, secret = ?, folder = ?, updated_at = ?
            WHERE id = 1
            """,
            (host, port, security, username, secret, folder, now),
        )
    else:
        conn.execute(
            """
            INSERT INTO mailbox_settings (id, host, port, security, username, secret, folder, updated_at)
            VALUES (1, ?, ?, ?, ?, ?, ?, ?)
            """,
            (host, port, security, username, secret, folder, now),
        )
    return get_settings(conn)


def scan_mailbox(conn: sqlite3.Connection, db_path: Path, client_factory=None) -> dict:
    row = conn.execute("SELECT * FROM mailbox_settings WHERE id = 1").fetchone()
    secret = _load_secret(conn, row["secret"]) if row is not None else ""
    if row is None or not row["host"] or not row["username"] or not secret:
        raise ReviewError("先把邮箱服务器、账号和授权码填好。授权码只留在这台电脑上。")
    if row["security"] not in _ALLOWED_SECURITY:
        raise ReviewError("邮箱连接只支持 SSL 或 STARTTLS。请先在设置里改掉不加密。")
    settings = {
        "host": row["host"],
        "port": row["port"],
        "security": row["security"],
        "username": row["username"],
        "secret": secret,
        "folder": row["folder"] or "INBOX",
    }
    factory = client_factory or _open_imap
    try:
        client = factory(settings)
        client.login(settings["username"], settings["secret"])
        folder = row["folder"] or "INBOX"
        status, _ = client.select(folder, readonly=True)
        if status != "OK":
            raise ReviewError("打不开这个邮箱文件夹。")
        status, data = client.search(None, "ALL")
        if status != "OK":
            raise ReviewError("邮箱没有返回邮件列表。")
        numbers = data[0].split()[-200:] if data and data[0] else []
        added = 0
        seen = 0
        for number in numbers:
            fetched = client.fetch(number, "(RFC822)")
            raw = _rfc822(fetched)
            if raw is None:
                continue
            message = email.message_from_bytes(raw)
            subject = _header(message.get("Subject"))
            sender = _header(message.get("From"))
            if not looks_like_statement(subject, sender):
                continue
            seen += 1
            message_id = (_header(message.get("Message-ID")) or f"uid-{number.decode(errors='ignore')}")[:240]
            received = _header(message.get("Date"))
            for filename, payload in iter_attachments(message):
                if _remember(conn, db_path, message_id, number.decode(errors="ignore"), subject, sender, received, filename, payload):
                    added += 1
        try:
            client.logout()
        except Exception:
            pass
    except ReviewError:
        raise
    except imaplib.IMAP4.error as exc:
        raise ReviewError("邮箱拒绝了登录或搜索。请核对账号、授权码和文件夹。") from exc
    except OSError as exc:
        raise ReviewError("连不上邮箱服务器。请核对地址、端口和加密方式。") from exc
    return {"seen_messages": seen, "new_attachments": added}


def list_pending(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        """
        SELECT * FROM mail_imports
        WHERE status = 'pending'
        ORDER BY created_at DESC, id DESC
        """
    ).fetchall()
    return [
        {
            "id": row["id"],
            "subject": row["subject"],
            "from_addr": row["from_addr"],
            "received_at": row["received_at"],
            "filename": row["filename"],
            "size_bytes": row["size_bytes"],
            "platform_guess": row["platform_guess"],
        }
        for row in rows
    ]


def pending_file(conn: sqlite3.Connection, db_path: Path, mail_id: int) -> tuple[str, bytes]:
    row = conn.execute("SELECT * FROM mail_imports WHERE id = ?", (mail_id,)).fetchone()
    if row is None or row["status"] != "pending":
        raise ReviewError("这份附件不在待导入列表里。")
    path = (db_path.parent / row["stored_path"]).resolve()
    root = (db_path.parent / MAIL_DIR_NAME).resolve()
    if root not in path.parents or not path.is_file():
        raise ReviewError("附件文件已经不在本机缓存里，请重新扫描邮箱。")
    return row["filename"], path.read_bytes()


def mark_imported(conn: sqlite3.Connection, mail_id: int) -> None:
    conn.execute("UPDATE mail_imports SET status = 'imported' WHERE id = ?", (mail_id,))


def looks_like_statement(subject: str, sender: str) -> bool:
    text = f"{subject} {sender}".lower()
    return any(hint.lower() in text for hint in HINTS)


def iter_attachments(message: Message) -> list[tuple[str, bytes]]:
    found = []
    for part in message.walk():
        filename = part.get_filename()
        if not filename:
            continue
        name = _header(filename)
        suffix = Path(name).suffix.lower()
        if suffix not in ATTACHMENT_SUFFIXES:
            continue
        payload = part.get_payload(decode=True) or b""
        found.append((Path(name).name, payload))
    return found


def _remember(conn, db_path: Path, message_id, uid, subject, sender, received, filename, payload) -> bool:
    existing = conn.execute(
        "SELECT id FROM mail_imports WHERE message_id = ? AND filename = ?",
        (message_id, filename),
    ).fetchone()
    if existing:
        return False
    directory = db_path.parent / MAIL_DIR_NAME
    stored = _store_attachment(directory, filename, payload)
    relative = f"{MAIL_DIR_NAME}/{stored.name}"
    guess = "wechat" if "微信" in f"{subject} {filename}" or "wechat" in filename.lower() else ""
    if "支付宝" in f"{subject} {filename}" or "alipay" in filename.lower():
        guess = "alipay"
    conn.execute(
        """
        INSERT INTO mail_imports (
            message_id, uid, subject, from_addr, received_at, filename, stored_path,
            size_bytes, status, platform_guess, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
        """,
        (message_id, uid, subject[:300], sender[:300], received[:120], filename, relative, len(payload), guess, utc_now()),
    )
    return True


def _store_attachment(directory: Path, filename: str, payload: bytes) -> Path:
    """Write one attachment to its own file. Same name in the same second must not clobber."""
    directory.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^0-9A-Za-z._\u4e00-\u9fff-]+", "_", filename)[:80] or "attachment"
    stamp = utc_now().replace(":", "").replace("-", "")
    for _ in range(8):
        stored = directory / f"{stamp}_{uuid.uuid4().hex[:8]}_{safe}"
        try:
            fd = os.open(stored, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            continue
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
        return stored
    raise ReviewError("附件缓存文件名冲突，请再扫描一次。")


def _database_path(conn: sqlite3.Connection) -> Path:
    listed = conn.execute("PRAGMA database_list").fetchone()
    name = listed[2] if listed is not None else ""
    if not name or name == ":memory:":
        raise ReviewError("找不到本机数据库，无法保存授权码。")
    return Path(name)


def _secret_file(conn: sqlite3.Connection) -> Path:
    return _database_path(conn).parent / "mailbox-secret"


def _write_secret_file(conn: sqlite3.Connection, secret: str) -> None:
    path = _secret_file(conn)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(secret)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _load_secret(conn: sqlite3.Connection, stored: str) -> str:
    """Return the authorization code. Move a legacy plaintext column value out of SQLite."""
    if not stored:
        return ""
    if stored == _SECRET_MARKER:
        path = _secret_file(conn)
        if not path.is_file():
            return ""
        return path.read_text(encoding="utf-8")
    _write_secret_file(conn, stored)
    conn.execute("UPDATE mailbox_settings SET secret = ? WHERE id = 1", (_SECRET_MARKER,))
    return stored


def _store_secret(conn: sqlite3.Connection, secret: str) -> str:
    """Persist the code beside the database. The column only keeps a marker."""
    path = _secret_file(conn)
    if not secret:
        if path.is_file():
            path.unlink()
        return ""
    _write_secret_file(conn, secret)
    return _SECRET_MARKER


def _open_imap(settings):
    host = settings["host"]
    port = int(settings["port"])
    if settings["security"] == "ssl":
        return imaplib.IMAP4_SSL(host, port)
    if settings["security"] != "starttls":
        raise ReviewError("邮箱连接只支持 SSL 或 STARTTLS。")
    client = imaplib.IMAP4(host, port)
    client.starttls()
    return client


def _rfc822(fetched) -> bytes | None:
    status, data = fetched
    if status != "OK" or not data:
        return None
    for item in data:
        if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], (bytes, bytearray)):
            return bytes(item[1])
    return None


def _header(value) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return str(value)
