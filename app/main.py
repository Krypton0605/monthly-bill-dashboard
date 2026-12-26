"""Local HTTP app. Binds to localhost by default and never leaves the machine."""

from __future__ import annotations

import ipaddress
import os
import re
import threading
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

from fastapi import Body, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.types import Scope

from app.constants import INCOME_BUCKETS, MAJORS, UNCATEGORIZED
from app.db import DEFAULT_DB, init_db, session, utc_now
from app.exporting import export_excel, export_markdown, export_range_excel, export_range_markdown
from app.icloud_sync import (
    SYNC_FILENAME,
    SyncError,
    _atomic_write_snapshot,
    build_sync_snapshot,
    default_icloud_sync_path,
    get_sync_status,
    merge_sync_snapshot,
    next_later_iso,
    remote_deleted_timestamp,
    write_sync_snapshot,
)
from app.importing import import_bytes
from app.mailbox import get_settings, list_pending, mark_imported, pending_file, save_settings, scan_mailbox
from app.parsing import ParseError
from app.refunds import (
    ReviewError,
    confirm_full,
    confirm_inline,
    confirm_partial,
    dismiss_inline,
    dismiss_unmatched,
    reject_link,
)
from app.reporting import (
    MONTH_QUEUES,
    build_category_orders,
    build_day,
    build_review,
    build_summary,
    build_transactions_filter,
)
from app.reviews import confirm_category, confirm_income, update_user_note

STATIC_DIR = Path(__file__).with_name("static")
INDEX = STATIC_DIR / "index.html"
MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
DATE_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$")


class NoStoreStaticFiles(StaticFiles):
    """Keep local js/css from sticking in Safari after small UI fixes."""

    async def get_response(self, path: str, scope: Scope):
        response = await super().get_response(path, scope)
        if path.endswith((".js", ".css")):
            response.headers["Cache-Control"] = "no-store"
        return response


def is_loopback_host(host: str | None) -> bool:
    text = (host or "").strip().lower()
    if text == "localhost":
        return True
    try:
        return ipaddress.ip_address(text).is_loopback
    except ValueError:
        return False


def _origin_is_local(origin: str) -> bool:
    parsed = urlparse(origin)
    if parsed.scheme not in {"http", "https"}:
        return False
    return is_loopback_host(parsed.hostname)


def create_app(
    db_path: Path | None = None,
    on_shutdown: Callable[[], None] | None = None,
    icloud_sync_path: Path | None = None,
) -> FastAPI:
    path = Path(db_path) if db_path is not None else Path(os.environ.get("WORKBENCH_DB", DEFAULT_DB))
    init_db(path)
    app = FastAPI(title="月末官方账单整理工作台")
    app.state.db_path = path
    app.state.on_shutdown = on_shutdown
    app.state.shutdown_triggered = False
    app.state.icloud_sync_path = Path(icloud_sync_path) if icloud_sync_path is not None else None
    app.state.last_seen_sync_stat = None
    app.state.last_sync_state = {
        "auto_sync_enabled": True,
        "last_attempt_at": None,
        "last_mode": None,
        "last_ok": None,
        "last_error": None,
        "last_merged_count": 0,
    }

    def _current_sync_file_stat() -> tuple[int, int] | None:
        dest = app.state.icloud_sync_path if app.state.icloud_sync_path is not None else default_icloud_sync_path()
        try:
            st = dest.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def _pull_icloud_if_changed(force: bool = False) -> None:
        stat_sig = _current_sync_file_stat()
        if stat_sig is None:
            return
        if not force and stat_sig == app.state.last_seen_sync_stat:
            return
        try:
            with session(path) as conn:
                info = merge_sync_snapshot(conn, app.state.icloud_sync_path)
                if info.get("merged", 0) > 0:
                    # Immediately rewrite the unified DB state to iCloud so iPhone sees the merged result right away
                    dest = (
                        app.state.icloud_sync_path
                        if app.state.icloud_sync_path is not None
                        else default_icloud_sync_path()
                    )
                    _atomic_write_snapshot(conn, dest)
            app.state.last_seen_sync_stat = _current_sync_file_stat()
            if info.get("merged", 0) > 0:
                app.state.last_sync_state = {
                    **app.state.last_sync_state,
                    "last_attempt_at": utc_now(),
                    "last_mode": "pull",
                    "last_ok": True,
                    "last_error": None,
                    "last_merged_count": int(info["merged"]),
                }
        except SyncError as exc:
            app.state.last_sync_state = {
                **app.state.last_sync_state,
                "last_attempt_at": utc_now(),
                "last_mode": "pull",
                "last_ok": False,
                "last_error": exc.message,
            }
        except Exception as exc:
            app.state.last_sync_state = {
                **app.state.last_sync_state,
                "last_attempt_at": utc_now(),
                "last_mode": "pull",
                "last_ok": False,
                "last_error": f"合并 iCloud 同步文件失败：{exc}",
            }

    def _auto_sync_icloud() -> None:
        attempted_at = utc_now()
        try:
            with session(path) as conn:
                result = write_sync_snapshot(conn, app.state.icloud_sync_path)
            app.state.last_seen_sync_stat = _current_sync_file_stat()
            app.state.last_sync_state = {
                "auto_sync_enabled": True,
                "last_attempt_at": attempted_at,
                "last_mode": "auto",
                "last_ok": True,
                "last_error": None,
                "last_merged_count": int(result.get("merged_from_icloud", 0)),
            }
        except SyncError as exc:
            app.state.last_sync_state = {
                "auto_sync_enabled": True,
                "last_attempt_at": attempted_at,
                "last_mode": "auto",
                "last_ok": False,
                "last_error": exc.message,
                "last_merged_count": 0,
            }
        except Exception as exc:
            app.state.last_sync_state = {
                "auto_sync_enabled": True,
                "last_attempt_at": attempted_at,
                "last_mode": "auto",
                "last_ok": False,
                "last_error": f"自动同步到 iCloud 失败：{exc}",
                "last_merged_count": 0,
            }

    # Pull any newer iPhone edits on startup
    _pull_icloud_if_changed(force=True)

    @app.middleware("http")
    async def reject_cross_origin_writes(request: Request, call_next):
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            origin = request.headers.get("origin")
            if origin and not _origin_is_local(origin):
                return JSONResponse(status_code=403, content={"detail": "只接受本机页面发起的修改。"})
        return await call_next(request)

    @app.get("/api/health")
    def health():
        return {"ok": True, "can_shutdown": app.state.on_shutdown is not None}

    @app.post("/api/shutdown")
    def shutdown():
        callback = app.state.on_shutdown
        if callback is None:
            raise HTTPException(status_code=400, detail="当前启动方式不支持从网页关闭，请在终端按 Ctrl+C 停止。")
        if not app.state.shutdown_triggered:
            app.state.shutdown_triggered = True
            timer = threading.Timer(0.15, callback)
            timer.daemon = True
            timer.start()
        return {"ok": True, "message": "工作台正在关闭，数据已保存在本机。"}

    @app.get("/api/summary")
    def summary(month: str):
        _require_month(month)
        _pull_icloud_if_changed()
        with session(path) as conn:
            return build_summary(conn, month)

    @app.get("/api/category-orders")
    def category_orders(month: str, category: str, subcategory: str):
        _require_month(month)
        category = (category or "").strip()
        subcategory = (subcategory or "").strip()
        if not category or not subcategory:
            raise HTTPException(status_code=400, detail="需要大类和小类。")
        _pull_icloud_if_changed()
        with session(path) as conn:
            return build_category_orders(conn, month, category, subcategory)

    @app.get("/api/transactions")
    def transactions(
        start: str,
        end: str,
        direction: str = "all",
        income_bucket: str = "",
        expense_category: str = "",
        expense_subcategory: str = "",
    ):
        _require_date(start)
        _require_date(end)
        if direction not in {"all", "in", "out"}:
            raise HTTPException(status_code=400, detail="类型只能是全部、收入或支出。")
        income_bucket = (income_bucket or "").strip()
        # The income category filter only applies while looking at income.
        if direction != "in" or income_bucket in {"", "all"}:
            income_bucket = ""
        elif income_bucket not in INCOME_BUCKETS:
            raise HTTPException(status_code=400, detail="收入分类不在约定的几种里。")
        expense_category = (expense_category or "").strip()
        # The expense category filter only applies while looking at expenses.
        if direction != "out" or expense_category in {"", "all"}:
            expense_category = ""
        elif expense_category not in (*MAJORS, UNCATEGORIZED):
            raise HTTPException(status_code=400, detail="支出大类不在约定的几种里。")
        expense_subcategory = (expense_subcategory or "").strip()
        # A subcategory only narrows an expense list, and only inside one major,
        # so 「其他」 under different majors is never mixed.
        if direction != "out" or not expense_category:
            expense_subcategory = ""
        elif expense_category == UNCATEGORIZED and expense_subcategory != UNCATEGORIZED:
            expense_subcategory = ""
        if start > end:
            raise HTTPException(status_code=400, detail="开始日期不能晚于结束日期。")
        _pull_icloud_if_changed()
        with session(path) as conn:
            return build_transactions_filter(
                conn, start, end, direction, income_bucket, expense_category, expense_subcategory
            )

    @app.get("/api/days/{day}")
    def day(day: str):
        _require_date(day)
        _pull_icloud_if_changed()
        with session(path) as conn:
            return build_day(conn, day)

    @app.get("/api/review")
    def review(month: str, queue: str = "refund"):
        _require_month(month)
        if queue not in MONTH_QUEUES:
            raise HTTPException(status_code=400, detail="队列只能是退款、分类或收入。")
        _pull_icloud_if_changed()
        with session(path) as conn:
            return build_review(conn, month, queue)

    @app.post("/api/review/refund")
    def review_refund(payload: dict = Body(...)):
        action = payload.get("action")
        if action in {"dismiss_unmatched", "confirm_inline", "dismiss_inline"}:
            try:
                tx_id = int(payload.get("tx_id"))
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=400, detail="缺少要处理的流水。") from exc
            try:
                with session(path) as conn:
                    if action == "dismiss_unmatched":
                        dismiss_unmatched(conn, tx_id)
                    elif action == "confirm_inline":
                        confirm_inline(conn, tx_id)
                    else:
                        dismiss_inline(conn, tx_id)
            except ReviewError as exc:
                raise HTTPException(status_code=400, detail=exc.message) from exc
            _auto_sync_icloud()
            return {"ok": True}
        try:
            link_id = int(payload.get("link_id"))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="缺少要处理的退款。") from exc
        try:
            with session(path) as conn:
                if action == "confirm_full":
                    confirm_full(conn, link_id)
                elif action == "partial":
                    confirm_partial(conn, link_id, _yuan_to_cents(payload.get("amount")))
                elif action == "reject":
                    reject_link(conn, link_id)
                else:
                    raise ReviewError("不认识这个操作。")
        except ReviewError as exc:
            raise HTTPException(status_code=400, detail=exc.message) from exc
        _auto_sync_icloud()
        return {"ok": True}

    @app.post("/api/review/category")
    def review_category(payload: dict = Body(...)):
        try:
            tx_id = int(payload.get("tx_id"))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="缺少要分类的流水。") from exc
        try:
            with session(path) as conn:
                result = confirm_category(
                    conn,
                    tx_id,
                    payload.get("category") or "",
                    payload.get("subcategory") or "",
                    remember=bool(payload.get("remember", True)),
                )
        except ReviewError as exc:
            raise HTTPException(status_code=400, detail=exc.message) from exc
        _auto_sync_icloud()
        return {
            "ok": True,
            "updated_count": result["updated_count"],
            "remembered_merchant": result["remembered_merchant"],
        }

    @app.post("/api/review/income")
    def review_income(payload: dict = Body(...)):
        try:
            tx_id = int(payload.get("tx_id"))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="缺少要分类的流水。") from exc
        try:
            with session(path) as conn:
                user_note = payload.get("user_note") if "user_note" in payload else None
                confirm_income(
                    conn,
                    tx_id,
                    payload.get("bucket") or "",
                    bool(payload.get("whitelist")),
                    user_note=user_note,
                )
        except ReviewError as exc:
            raise HTTPException(status_code=400, detail=exc.message) from exc
        _auto_sync_icloud()
        return {"ok": True}

    @app.post("/api/transactions/note")
    def transaction_note(payload: dict = Body(...)):
        try:
            tx_id = int(payload.get("tx_id"))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="缺少要备注的流水。") from exc
        try:
            with session(path) as conn:
                saved = update_user_note(conn, tx_id, payload.get("user_note") or "")
        except ReviewError as exc:
            raise HTTPException(status_code=400, detail=exc.message) from exc
        _auto_sync_icloud()
        return {"ok": True, "user_note": saved}

    @app.get("/api/mailbox")
    def mailbox_get():
        with session(path) as conn:
            return get_settings(conn)

    @app.post("/api/mailbox")
    def mailbox_save(payload: dict = Body(...)):
        try:
            with session(path) as conn:
                return save_settings(conn, payload)
        except ReviewError as exc:
            raise HTTPException(status_code=400, detail=exc.message) from exc

    @app.post("/api/mailbox/scan")
    def mailbox_scan():
        try:
            with session(path) as conn:
                result = scan_mailbox(conn, path)
                result["pending"] = list_pending(conn)
                return result
        except ReviewError as exc:
            raise HTTPException(status_code=400, detail=exc.message) from exc

    @app.get("/api/mailbox/pending")
    def mailbox_pending():
        with session(path) as conn:
            return {"items": list_pending(conn)}

    @app.post("/api/mailbox/import")
    def mailbox_import(payload: dict = Body(...)):
        try:
            mail_id = int(payload.get("id"))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="缺少要导入的附件。") from exc
        try:
            with session(path) as conn:
                filename, data = pending_file(conn, path, mail_id)
            outcome = import_bytes(
                path,
                filename,
                data,
                payload.get("password") or None,
                sync_path=app.state.icloud_sync_path,
            )
            with session(path) as conn:
                mark_imported(conn, mail_id)
        except (ReviewError, ParseError) as exc:
            raise HTTPException(status_code=400, detail=exc.message) from exc
        _auto_sync_icloud()
        return outcome

    @app.get("/api/export/markdown")
    def export_md(month: str):
        _require_month(month)
        with session(path) as conn:
            text = export_markdown(conn, month)
        return Response(
            content=text.encode("utf-8"),
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{month}-bill.md"'},
        )

    @app.get("/api/export/excel")
    def export_xlsx(month: str):
        _require_month(month)
        with session(path) as conn:
            payload = export_excel(conn, month)
        return Response(
            content=payload,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{month}-bill.xlsx"'},
        )

    @app.get("/api/export/range/markdown")
    def export_range_md(
        start: str,
        end: str,
        direction: str = "all",
        income_bucket: str = "",
        expense_category: str = "",
        expense_subcategory: str = "",
    ):
        start, end, direction, income_bucket, expense_category, expense_subcategory = _validate_filter_params(
            start, end, direction, income_bucket, expense_category, expense_subcategory
        )
        with session(path) as conn:
            text = export_range_markdown(
                conn, start, end, direction, income_bucket, expense_category, expense_subcategory
            )
        return Response(
            content=text.encode("utf-8"),
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{start}_to_{end}-bill.md"'},
        )

    @app.get("/api/export/range/excel")
    def export_range_xlsx(
        start: str,
        end: str,
        direction: str = "all",
        income_bucket: str = "",
        expense_category: str = "",
        expense_subcategory: str = "",
    ):
        start, end, direction, income_bucket, expense_category, expense_subcategory = _validate_filter_params(
            start, end, direction, income_bucket, expense_category, expense_subcategory
        )
        with session(path) as conn:
            payload = export_range_excel(
                conn, start, end, direction, income_bucket, expense_category, expense_subcategory
            )
        return Response(
            content=payload,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{start}_to_{end}-bill.xlsx"'},
        )

    @app.get("/api/transactions/deleted")
    def deleted_transactions():
        _pull_icloud_if_changed()
        with session(path) as conn:
            rows = conn.execute(
                """
                SELECT id, platform, transacted_at, merchant, description, amount_cents, direction, user_note, updated_at
                FROM transactions
                WHERE deleted = 1
                ORDER BY transacted_at DESC, id DESC
                """
            ).fetchall()
        return {
            "count": len(rows),
            "items": [
                {
                    "id": int(row["id"]),
                    "platform": row["platform"],
                    "transacted_at": row["transacted_at"],
                    "merchant": row["merchant"] or "",
                    "description": row["description"] or "",
                    "amount_cents": int(row["amount_cents"]),
                    "direction": row["direction"],
                    "user_note": row["user_note"] or "",
                    "updated_at": row["updated_at"],
                }
                for row in rows
            ],
        }

    @app.post("/api/transactions/restore")
    def restore_transaction(payload: dict = Body(...)):
        try:
            tx_id = int(payload.get("tx_id"))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="缺少要恢复的流水。") from exc
        with session(path) as conn:
            row = conn.execute(
                "SELECT id, dedup_fingerprint, deleted, deleted_updated_at, updated_at FROM transactions WHERE id = ?",
                (tx_id,),
            ).fetchone()
            if row is None or int(row["deleted"] or 0) != 1:
                raise HTTPException(status_code=404, detail="没有找到可恢复的已删除流水。")
            remote_del_ts = remote_deleted_timestamp(row["dedup_fingerprint"], app.state.icloud_sync_path)
            restore_ts = next_later_iso(row["deleted_updated_at"], row["updated_at"], remote_del_ts)
            conn.execute(
                """
                UPDATE transactions
                SET deleted = 0, deleted_updated_at = ?, updated_at = ?
                WHERE id = ? AND deleted = 1
                """,
                (restore_ts, restore_ts, tx_id),
            )
        _auto_sync_icloud()
        return {"ok": True}

    @app.get("/api/export/sync-json")
    def export_sync_json():
        import json as _json

        _pull_icloud_if_changed()
        with session(path) as conn:
            snapshot = build_sync_snapshot(conn)
        payload = _json.dumps(snapshot, ensure_ascii=False, indent=2).encode("utf-8")
        return Response(
            content=payload,
            media_type="application/json; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{SYNC_FILENAME}"'},
        )

    @app.get("/api/sync/icloud/status")
    def sync_icloud_status():
        _pull_icloud_if_changed()
        status = get_sync_status(app.state.icloud_sync_path)
        status.update(app.state.last_sync_state)
        return status

    @app.post("/api/sync/icloud")
    def sync_icloud():
        attempted_at = utc_now()
        try:
            with session(path) as conn:
                result = write_sync_snapshot(conn, app.state.icloud_sync_path)
            app.state.last_seen_sync_stat = _current_sync_file_stat()
            app.state.last_sync_state = {
                "auto_sync_enabled": True,
                "last_attempt_at": attempted_at,
                "last_mode": "manual",
                "last_ok": True,
                "last_error": None,
                "last_merged_count": int(result.get("merged_from_icloud", 0)),
            }
            return result
        except SyncError as exc:
            app.state.last_sync_state = {
                "auto_sync_enabled": True,
                "last_attempt_at": attempted_at,
                "last_mode": "manual",
                "last_ok": False,
                "last_error": exc.message,
                "last_merged_count": 0,
            }
            raise HTTPException(status_code=400, detail=exc.message) from exc

    @app.post("/api/import")
    async def import_file(file: UploadFile = File(...), password: str = Form("")):
        payload = await file.read()
        if len(payload) > 32 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="文件超过 32MB。请按月导出后再导入。")
        try:
            outcome = import_bytes(
                path,
                file.filename or "upload",
                payload,
                password or None,
                sync_path=app.state.icloud_sync_path,
            )
        except ParseError as exc:
            raise HTTPException(status_code=400, detail=exc.message) from exc
        _auto_sync_icloud()
        return outcome.as_dict()

    @app.get("/")
    @app.get("/import")
    @app.get("/review")
    @app.get("/settings")
    @app.get("/orders")
    def pages():
        return FileResponse(INDEX, headers={"Cache-Control": "no-store"})

    app.mount("/static", NoStoreStaticFiles(directory=STATIC_DIR), name="static")
    return app


def _validate_filter_params(
    start: str,
    end: str,
    direction: str,
    income_bucket: str,
    expense_category: str,
    expense_subcategory: str,
) -> tuple[str, str, str, str, str, str]:
    _require_date(start)
    _require_date(end)
    if direction not in {"all", "in", "out"}:
        raise HTTPException(status_code=400, detail="类型只能是全部、收入或支出。")
    income_bucket = (income_bucket or "").strip()
    if direction != "in" or income_bucket in {"", "all"}:
        income_bucket = ""
    elif income_bucket not in INCOME_BUCKETS:
        raise HTTPException(status_code=400, detail="收入分类不在约定的几种里。")
    expense_category = (expense_category or "").strip()
    if direction != "out" or expense_category in {"", "all"}:
        expense_category = ""
    elif expense_category not in (*MAJORS, UNCATEGORIZED):
        raise HTTPException(status_code=400, detail="支出大类不在约定的几种里。")
    expense_subcategory = (expense_subcategory or "").strip()
    if direction != "out" or not expense_category:
        expense_subcategory = ""
    elif expense_category == UNCATEGORIZED and expense_subcategory != UNCATEGORIZED:
        expense_subcategory = ""
    if start > end:
        raise HTTPException(status_code=400, detail="开始日期不能晚于结束日期。")
    return start, end, direction, income_bucket, expense_category, expense_subcategory


def _require_month(month: str) -> None:
    if not MONTH_RE.fullmatch(month or ""):
        raise HTTPException(status_code=400, detail="月份格式应为 YYYY-MM。")


def _require_date(value: str) -> None:
    if not DATE_RE.fullmatch(value or ""):
        raise HTTPException(status_code=400, detail="日期格式应为 YYYY-MM-DD。")
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="没有这一天。") from exc


def _yuan_to_cents(value) -> int:
    text = str(value or "").strip().replace("元", "").replace(",", "").replace("，", "")
    try:
        quantized = Decimal(text).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except Exception as exc:
        raise ReviewError("金额格式不对，例如 12.50。") from exc
    return int(quantized * 100)


def __getattr__(name: str):
    """Build the ASGI app on first use so importing this module does not create a database."""
    if name == "app":
        application = create_app()
        globals()["app"] = application
        return application
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
