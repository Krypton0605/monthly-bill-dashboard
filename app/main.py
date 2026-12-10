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

from app.db import DEFAULT_DB, init_db, session
from app.exporting import export_excel, export_markdown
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
from app.reporting import MONTH_QUEUES, build_category_orders, build_day, build_review, build_summary
from app.reviews import confirm_category, confirm_income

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
) -> FastAPI:
    path = Path(db_path) if db_path is not None else Path(os.environ.get("WORKBENCH_DB", DEFAULT_DB))
    init_db(path)
    app = FastAPI(title="月末官方账单整理工作台")
    app.state.db_path = path
    app.state.on_shutdown = on_shutdown
    app.state.shutdown_triggered = False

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
        with session(path) as conn:
            return build_summary(conn, month)

    @app.get("/api/category-orders")
    def category_orders(month: str, category: str, subcategory: str):
        _require_month(month)
        category = (category or "").strip()
        subcategory = (subcategory or "").strip()
        if not category or not subcategory:
            raise HTTPException(status_code=400, detail="需要大类和小类。")
        with session(path) as conn:
            return build_category_orders(conn, month, category, subcategory)

    @app.get("/api/days/{day}")
    def day(day: str):
        if not DATE_RE.fullmatch(day):
            raise HTTPException(status_code=400, detail="日期格式应为 YYYY-MM-DD。")
        try:
            datetime.strptime(day, "%Y-%m-%d")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="没有这一天。") from exc
        with session(path) as conn:
            return build_day(conn, day)

    @app.get("/api/review")
    def review(month: str, queue: str = "refund"):
        _require_month(month)
        if queue not in MONTH_QUEUES:
            raise HTTPException(status_code=400, detail="队列只能是退款、分类或收入。")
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
        return {"ok": True}

    @app.post("/api/review/category")
    def review_category(payload: dict = Body(...)):
        try:
            tx_id = int(payload.get("tx_id"))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="缺少要分类的流水。") from exc
        try:
            with session(path) as conn:
                confirm_category(conn, tx_id, payload.get("category") or "", payload.get("subcategory") or "")
        except ReviewError as exc:
            raise HTTPException(status_code=400, detail=exc.message) from exc
        return {"ok": True}

    @app.post("/api/review/income")
    def review_income(payload: dict = Body(...)):
        try:
            tx_id = int(payload.get("tx_id"))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="缺少要分类的流水。") from exc
        try:
            with session(path) as conn:
                confirm_income(conn, tx_id, payload.get("bucket") or "", bool(payload.get("whitelist")))
        except ReviewError as exc:
            raise HTTPException(status_code=400, detail=exc.message) from exc
        return {"ok": True}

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
            outcome = import_bytes(path, filename, data, payload.get("password") or None)
            with session(path) as conn:
                mark_imported(conn, mail_id)
        except (ReviewError, ParseError) as exc:
            raise HTTPException(status_code=400, detail=exc.message) from exc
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

    @app.post("/api/import")
    async def import_file(file: UploadFile = File(...), password: str = Form("")):
        payload = await file.read()
        if len(payload) > 32 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="文件超过 32MB。请按月导出后再导入。")
        try:
            outcome = import_bytes(path, file.filename or "upload", payload, password or None)
        except ParseError as exc:
            raise HTTPException(status_code=400, detail=exc.message) from exc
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


def _require_month(month: str) -> None:
    if not MONTH_RE.fullmatch(month or ""):
        raise HTTPException(status_code=400, detail="月份格式应为 YYYY-MM。")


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
