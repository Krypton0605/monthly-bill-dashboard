"""Parsers for official WeChat personal-reconciliation workbooks and Alipay CSVs.

Layouts follow public writeups (BeeCount wiki, 钱迹 import notes, and widely
quoted export samples): preamble rows, then a header, then detail lines.
WeChat amounts often keep a yen sign. Alipay CSV is often GBK, and the older
web export pads header cells with spaces. A file that does not match raises
ParseError with a Chinese message and is not imported.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

MAX_SCAN_ROWS = 400
# WeChat's own note: 充值/提现/理财通/零钱通/信用卡还款 count as 中性交易
# even when the 收/支 cell still says 支出 or 收入.
_WECHAT_NEUTRAL_HINTS = ("充值", "提现", "理财通", "零钱通", "信用卡还款", "还信用卡", "转入零钱", "零钱转入", "零钱通存", "零钱通取")
MAX_DATA_ROWS = 100_000

_DATE_RE = re.compile(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}")
_LONG_ID_RE = re.compile(r"\d{10,}")
_SCI_RE = re.compile(r"[eE]\+")
_AMOUNT_RE = re.compile(r"\d+(\.\d+)?")
_SEPARATOR_RE = re.compile(r"^[-—－_\s]{4,}$")
_FOOTER_HINTS = (
    "导出时间",
    "特别提示",
    "特别说明",
    "交易记录明细列表结束",
    "本明细",
    "本文件",
    "电子客户回单",
    "仅供个人对账",
)


class ParseError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


@dataclass
class ParsedTransaction:
    platform: str
    layout: str
    order_id: str
    merchant_order_id: str
    transacted_at: str
    merchant: str
    description: str
    amount_cents: int
    direction: str
    payment_method: str
    status: str
    tx_type: str
    platform_category: str
    counterparty_account: str
    remark: str
    fund_status: str
    refunded_amount_cents: int | None
    service_fee_cents: int | None
    source_row: int


@dataclass
class ParseResult:
    platform: str
    layout: str
    transactions: list[ParsedTransaction] = field(default_factory=list)
    filename: str = ""


def parse_upload(filename: str, data: bytes, password: str | None = None) -> ParseResult:
    name = Path(filename or "upload").name
    if not data:
        raise ParseError("文件是空的。")
    if len(data) > 32 * 1024 * 1024:
        raise ParseError("文件超过 32MB。请按月导出后再导入。")

    lower = name.lower()
    if lower.endswith(".pdf") or data.startswith(b"%PDF"):
        raise ParseError("这是 PDF。用作证明材料的盖章 PDF 不能解析，请改下「用于个人对账」的 Excel。")
    if lower.endswith(".xls") and not lower.endswith(".xlsx"):
        raise ParseError("请使用微信「用于个人对账」导出的 .xlsx。旧版 .xls 这一版不读。")

    if lower.endswith(".zip") or (_is_zip(data) and not _is_ooxml_xlsx(data) and not lower.endswith(".csv")):
        inner_name, inner = _read_zip(data, password)
        if inner_name.lower().endswith(".zip") or (_is_zip(inner) and not _is_ooxml_xlsx(inner)):
            raise ParseError("压缩包里还是压缩包。请解压到 Excel 或 CSV 再上传。")
        result = parse_upload(inner_name, inner, password=None)
        result.filename = name
        return result

    if lower.endswith(".xlsx") or _is_ooxml_xlsx(data):
        if lower.endswith(".xlsx") and _is_zip(data) and not _is_ooxml_xlsx(data) and _zip_is_encrypted(data):
            raise ParseError("这个文件看起来是加密压缩包，不是已经解压的 Excel。请改用 .zip 并填写密码，或先解压再上传。")
        result = parse_wechat_xlsx(data)
        result.filename = name
        return result

    if lower.endswith(".csv") or _looks_textual(data):
        result = parse_alipay_or_wechat_csv(data)
        result.filename = name
        return result

    raise ParseError("不支持这种文件。请上传微信「用于个人对账」Excel（.xlsx）、支付宝交易记录 CSV，或官方发来的加密压缩包（.zip）。")


def parse_wechat_xlsx(data: bytes) -> ParseResult:
    """Parse an official WeChat personal-reconciliation workbook.

    Also accepts an Alipay CSV that someone re-saved as .xlsx, since that
    happens often when opening the file in WPS or Excel first.
    """
    from openpyxl import load_workbook

    try:
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:
        raise ParseError("这个 Excel 打不开。请确认它是微信「用于个人对账」导出的 xlsx，而不是改坏的文件。") from exc
    try:
        found = None
        partial_message = None
        for sheet in workbook.worksheets:
            rows = [tuple(row) for row in sheet.iter_rows(values_only=True)]
            header, partial = _find_header(rows)
            if header is not None:
                found = (rows, header)
                break
            if partial:
                partial_message = partial
        if found is None:
            if partial_message:
                raise ParseError(partial_message)
            raise ParseError(
                "这不像微信或支付宝的账单明细：没有找到「交易时间」和交易单号一类表头。盖章证明用 PDF 不能导入。"
            )
        rows, (index, mapping, layout) = found
        platform = "wechat" if layout == "wechat" else "alipay"
        transactions = _parse_rows(rows, index, mapping, layout, platform)
    finally:
        workbook.close()
    if not transactions:
        raise ParseError("找到了表头，但没有可导入的交易。")
    return ParseResult(platform=platform, layout=layout, transactions=transactions)


def parse_alipay_or_wechat_csv(data: bytes) -> ParseResult:
    text = _decode_csv(data)
    lines = text.splitlines()
    header_at: int | None = None
    mapping: dict[str, int] | None = None
    layout: str | None = None
    partial: str | None = None
    for index, line in enumerate(lines[:MAX_SCAN_ROWS]):
        if not line.strip():
            continue
        cells = _split_line(line)
        found = _classify_cells(cells)
        if found is None:
            continue
        kind, header_map = found
        if kind.startswith("partial:"):
            partial = kind.split(":", 1)[1]
            continue
        header_at = index
        mapping = header_map
        layout = kind
        break
    if header_at is None or mapping is None or layout is None:
        if partial:
            raise ParseError(partial)
        raise ParseError(
            "没有找到交易明细表头。请确认这是支付宝官方导出的 CSV（或微信明细 CSV），并且没有被错误地另存编码。"
        )
    delimited = lines[header_at]
    rows: list[tuple] = []
    # Rebuild a table whose first row is the header, matching the xlsx path.
    rows.append(tuple(_split_line(delimited)))
    for line in lines[header_at + 1 :]:
        rows.append(tuple(_split_line(line)))
    # source rows must stay aligned with the original file, so parse with an offset.
    transactions = _parse_rows(rows, 0, mapping, layout, "wechat" if layout == "wechat" else "alipay", row_base=header_at)
    if not transactions:
        raise ParseError("找到了表头，但没有可导入的交易。")
    platform = "wechat" if layout == "wechat" else "alipay"
    return ParseResult(platform=platform, layout=layout, transactions=transactions)


def _parse_rows(
    rows: list[tuple],
    header_index: int,
    mapping: dict[str, int],
    layout: str,
    platform: str,
    row_base: int = 0,
) -> list[ParsedTransaction]:
    problems: list[str] = []
    transactions: list[ParsedTransaction] = []
    started = False
    seen = 0
    for offset, row in enumerate(rows[header_index + 1 :]):
        if seen >= MAX_DATA_ROWS:
            raise ParseError("这份账单超过 10 万行，这一版先不导入这么大的文件。")
        source_row = row_base + header_index + offset + 2
        if _row_is_blank(row):
            continue
        # A row that looks like a transaction is always parsed as one. WeChat
        # product text often contains "收款方备注:", which used to match a bare
        # "注:" footer hint and stop the table early. Official footers such as
        # "导出时间:[...]" also contain a date, so those known footer lines still
        # end the table after it has started; they are not treated as transactions.
        looks_like_tx = _row_looks_like_tx(row)
        is_footer = _is_known_footer(_row_text(row))
        if looks_like_tx and not is_footer:
            started = True
            seen += 1
            try:
                transactions.append(_build_transaction(row, mapping, layout, platform, source_row))
            except ParseError:
                raise
            except ValueError as exc:
                problems.append(f"第 {source_row} 行{exc}")
                if len(problems) >= 3:
                    break
            continue
        if is_footer:
            if started:
                break
            continue
        if not started:
            continue
        snippet = _row_text(row).strip().replace("\n", " ")[:40]
        raise ParseError(f"第 {source_row} 行不像交易，也不像账单说明（{snippet}）。整份文件没有写入。")
    if problems:
        extra = ""
        if len(problems) >= 3:
            extra = " 整份文件没有写入。"
        raise ParseError("；".join(problems) + "。" + extra if not problems[0].endswith("。") else "；".join(problems))
    return transactions


def _build_transaction(row, mapping, layout: str, platform: str, source_row: int) -> ParsedTransaction:
    if layout == "wechat":
        when = _require_time(_raw(row, mapping, "交易时间"), source_row)
        direction = _require_direction(_raw(row, mapping, "收/支"), source_row)
        amount = _require_amount(_first_raw(row, mapping, "金额(元)", "金额"), source_row)
        order_id = _clean_id(_raw(row, mapping, "交易单号"), source_row)
        merchant_order_id = _clean_id(_raw(row, mapping, "商户单号"), source_row)
        merchant = _clean_text(_raw(row, mapping, "交易对方"))
        description = _clean_text(_raw(row, mapping, "商品"))
        tx_type = _clean_text(_raw(row, mapping, "交易类型"))
        status = _clean_text(_raw(row, mapping, "当前状态"))
        method = _clean_text(_raw(row, mapping, "支付方式"))
        remark = _clean_text(_raw(row, mapping, "备注"))
        platform_category = ""
        account = ""
        fund_status = ""
        refunded = None
        service = None
    elif layout == "alipay_app":
        when = _require_time(_raw(row, mapping, "交易时间"), source_row)
        direction = _require_direction(_raw(row, mapping, "收/支"), source_row)
        amount = _require_amount(_first_raw(row, mapping, "金额", "金额(元)"), source_row)
        order_id = _clean_id(_first_raw(row, mapping, "交易订单号", "交易号"), source_row)
        merchant_order_id = _clean_id(_raw(row, mapping, "商家订单号"), source_row)
        merchant = _clean_text(_raw(row, mapping, "交易对方"))
        description = _clean_text(_raw(row, mapping, "商品说明"))
        platform_category = _clean_text(_raw(row, mapping, "交易分类"))
        tx_type = ""
        status = _clean_text(_raw(row, mapping, "交易状态"))
        method = _clean_text(_raw(row, mapping, "收/付款方式"))
        remark = _clean_text(_raw(row, mapping, "备注"))
        account = _clean_text(_raw(row, mapping, "对方账号"))
        fund_status = ""
        refunded = None
        service = None
    else:
        paid_at = _raw(row, mapping, "付款时间")
        created_at = _raw(row, mapping, "交易创建时间")
        when_value = paid_at if not _is_empty(paid_at) else created_at
        when = _require_time(when_value, source_row)
        direction = _require_direction(_raw(row, mapping, "收/支"), source_row)
        amount = _require_amount(_first_raw(row, mapping, "金额(元)", "金额"), source_row)
        order_id = _clean_id(_raw(row, mapping, "交易号"), source_row)
        merchant_order_id = _clean_id(_raw(row, mapping, "商家订单号"), source_row)
        merchant = _clean_text(_raw(row, mapping, "交易对方"))
        description = _clean_text(_raw(row, mapping, "商品名称"))
        tx_type = _clean_text(_raw(row, mapping, "类型"))
        platform_category = ""
        status = _clean_text(_raw(row, mapping, "交易状态"))
        method = ""
        remark = _clean_text(_raw(row, mapping, "备注"))
        account = ""
        fund_status = _clean_text(_raw(row, mapping, "资金状态"))
        refunded = _optional_amount(_raw(row, mapping, "成功退款(元)"), source_row)
        service = _optional_amount(_raw(row, mapping, "服务费(元)"), source_row)

    if not order_id and not merchant and not description:
        raise ValueError("缺少交易单号和对方，无法识别")
    if layout == "wechat" and _is_wechat_neutral(tx_type):
        direction = "neutral"

    return ParsedTransaction(
        platform=platform,
        layout=layout,
        order_id=order_id,
        merchant_order_id=merchant_order_id,
        transacted_at=when,
        merchant=merchant,
        description=description,
        amount_cents=amount,
        direction=direction,
        payment_method=method,
        status=status,
        tx_type=tx_type,
        platform_category=platform_category,
        counterparty_account=account,
        remark=remark,
        fund_status=fund_status,
        refunded_amount_cents=refunded,
        service_fee_cents=service,
        source_row=source_row,
    )


def _find_header(rows: list[tuple]) -> tuple[tuple[int, dict[str, int], str] | None, str | None]:
    partial = None
    for index, row in enumerate(rows[:MAX_SCAN_ROWS]):
        found = _classify_cells(row)
        if found is None:
            continue
        kind, mapping = found
        if kind.startswith("partial:"):
            partial = kind.split(":", 1)[1]
            continue
        if kind in {"wechat", "alipay_app", "alipay_classic"}:
            return (index, mapping, kind), None
    return None, partial


def _classify_cells(cells) -> tuple[str, dict[str, int]] | None:
    mapping = _header_map(cells)
    if not mapping:
        return None
    keys = set(mapping)
    has_dir = "收/支" in keys
    has_amt = "金额(元)" in keys or "金额" in keys
    has_time = "交易时间" in keys or "付款时间" in keys or "交易创建时间" in keys
    if "交易单号" in keys and "交易时间" in keys and has_dir and has_amt:
        return "wechat", mapping
    if "交易时间" in keys and has_dir and has_amt and (
        "交易订单号" in keys or "商品说明" in keys or "交易分类" in keys
    ):
        return "alipay_app", mapping
    if "交易号" in keys and has_dir and has_amt and (
        "付款时间" in keys or "交易创建时间" in keys or "商品名称" in keys
    ):
        return "alipay_classic", mapping
    if has_time and not has_dir and (has_amt or "交易单号" in keys or "交易号" in keys or "交易订单号" in keys):
        return "partial:找到了疑似表头，但缺少「收/支」列。请上传官方导出的原始文件，不要删改列名。", mapping
    if has_time and has_dir and not has_amt:
        return "partial:找到了疑似表头，但缺少金额列。请上传官方导出的原始文件，不要删改列名。", mapping
    if has_dir and has_amt and has_time and "交易单号" not in keys and "交易订单号" not in keys and "交易号" not in keys:
        return (
            "partial:找到了疑似表头，但缺少交易单号（微信的「交易单号」，或支付宝的「交易订单号 / 交易号」）。",
            mapping,
        )
    return None


def _header_map(cells) -> dict[str, int]:
    mapping: dict[str, int] = {}
    for index, cell in enumerate(cells):
        if cell is None:
            continue
        key = _norm_header(cell)
        if key and key not in mapping:
            mapping[key] = index
    return mapping


def _norm_header(value) -> str:
    text = str(value).replace("\ufeff", "").strip()
    text = text.replace("（", "(").replace("）", ")")
    text = re.sub(r"\s+", "", text)
    return text


def _decode_csv(data: bytes) -> str:
    decoded: list[tuple[str, str]] = []
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            text = data.decode(encoding)
        except UnicodeDecodeError:
            continue
        if not any(item[1] == text for item in decoded):
            decoded.append((encoding, text))
    if not decoded:
        raise ParseError("文件编码无法识别。支付宝 CSV 一般是 GBK。请上传官方原始文件，不要用错误编码另存。")

    def score(text: str) -> int:
        return sum(token in text for token in ("交易", "收/支", "支付宝", "微信", "金额", "交易订单号", "交易单号"))

    decoded.sort(key=lambda item: score(item[1]), reverse=True)
    best = decoded[0][1]
    if score(best) == 0:
        # Decoded but looks nothing like a bill — still return so the header
        # scanner can raise a clearer "没有找到表头" message.
        return best
    return best


def _split_line(line: str) -> list[str]:
    delimiter = "\t" if line.count("\t") > line.count(",") else ","
    return next(csv.reader([line], delimiter=delimiter))


def _raw(row, mapping: dict[str, int], key: str):
    index = mapping.get(key)
    if index is None or index >= len(row):
        return None
    return row[index]


def _first_raw(row, mapping: dict[str, int], *keys: str):
    for key in keys:
        value = _raw(row, mapping, key)
        if not _is_empty(value):
            return value
    for key in keys:
        if key in mapping:
            return _raw(row, mapping, key)
    return None


def _is_empty(value) -> bool:
    if value is None:
        return True
    if isinstance(value, str) and not value.strip():
        return True
    return False


def _require_time(value, source_row: int) -> str:
    if _is_empty(value):
        raise ValueError("没有交易时间，无法识别")
    try:
        parsed = _parse_datetime(value)
    except ValueError:
        raise ValueError(f"的时间「{_short(value)}」无法识别，整份文件没有写入") from None
    return parsed.strftime("%Y-%m-%d %H:%M:%S")


def _parse_datetime(value) -> datetime:
    if isinstance(value, datetime):
        return value.replace(tzinfo=None, microsecond=0)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    text = re.sub(r"\s+", " ", str(value).strip())
    text = text.replace("/", "-").replace(".", "-")
    matched = re.fullmatch(
        r"(\d{4})-(\d{1,2})-(\d{1,2})(?: (\d{1,2}):(\d{2})(?::(\d{2}))?)?",
        text,
    )
    if matched:
        year, month, day, hour, minute, second = matched.groups()
        return datetime(
            int(year),
            int(month),
            int(day),
            int(hour or 0),
            int(minute or 0),
            int(second or 0),
        )
    raise ValueError(text)


def _is_wechat_neutral(tx_type: str) -> bool:
    return any(hint in tx_type for hint in _WECHAT_NEUTRAL_HINTS)


def _require_direction(value, source_row: int) -> str:
    if value is None or (isinstance(value, str) and value.strip() == ""):
        raise ValueError("没有「收/支」，整份文件没有写入")
    text = str(value).strip()
    if text in {"支出", "支"}:
        return "out"
    if text in {"收入", "收"}:
        return "in"
    if text in {"/", "／", "不计收支", "中性交易", "其他", "其它", "-"}:
        return "neutral"
    raise ValueError(f"的「收/支」是「{_short(text)}」，无法识别，整份文件没有写入")


def _require_amount(value, source_row: int) -> int:
    if _is_empty(value):
        raise ValueError("没有金额，整份文件没有写入")
    try:
        return abs(_parse_cents(value))
    except ValueError:
        raise ValueError(f"的金额「{_short(value)}」无法识别，整份文件没有写入") from None


def _optional_amount(value, source_row: int) -> int | None:
    if _is_empty(value):
        return None
    try:
        return abs(_parse_cents(value))
    except ValueError:
        raise ValueError(f"的金额「{_short(value)}」无法识别，整份文件没有写入") from None


def _parse_cents(value) -> int:
    if isinstance(value, bool):
        raise ValueError("bad")
    if isinstance(value, (int, float)):
        return int(round(float(value) * 100))
    text = str(value).strip()
    for token in ("¥", "￥", "元", ",", "，", " ", "\u00a0"):
        text = text.replace(token, "")
    text = text.replace("＋", "+").replace("－", "-")
    if text.startswith("+"):
        text = text[1:]
    sign = 1
    if text.startswith("-"):
        sign = -1
        text = text[1:]
    if not _AMOUNT_RE.fullmatch(text):
        raise ValueError(text)
    quantized = Decimal(text).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return sign * int(quantized * 100)


def _clean_id(value, source_row: int) -> str:
    if _is_empty(value):
        return ""
    if isinstance(value, float):
        if not value.is_integer():
            text = str(value).strip()
        else:
            text = str(int(value))
    elif isinstance(value, int) and not isinstance(value, bool):
        text = str(value)
    else:
        text = str(value).strip()
    if _SCI_RE.search(text):
        raise ParseError(
            f"第 {source_row} 行的交易单号看起来被表格存成了数字，精度可能已经丢了。请改用官方原始文件，整份文件没有写入。"
        )
    if text in {"/", "／", "-", "—", "无", "None"}:
        return ""
    return text


def _clean_text(value) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if text in {"/", "／", "-", "—", "None"}:
        return ""
    return text


def _short(value) -> str:
    text = str(value).strip().replace("\n", " ")
    return text[:24]


def _row_is_blank(row) -> bool:
    return all(_is_empty(cell) for cell in row)


def _row_text(row) -> str:
    return " ".join(str(cell) for cell in row if not _is_empty(cell))


def _row_looks_like_tx(row) -> bool:
    for cell in row:
        if isinstance(cell, datetime):
            return True
        if isinstance(cell, date) and not isinstance(cell, datetime):
            return True
        if cell is None:
            continue
        text = str(cell)
        if _DATE_RE.search(text) or _LONG_ID_RE.search(text):
            return True
    return False


def _is_known_footer(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return True
    if _SEPARATOR_RE.fullmatch(stripped):
        return True
    # Official comment footers start the line, e.g. "注：本明细仅供个人对账".
    # Do not treat a cell substring such as "收款方备注:" as a footer.
    if stripped.startswith("注:") or stripped.startswith("注："):
        return True
    return any(hint in stripped for hint in _FOOTER_HINTS)


def _looks_textual(data: bytes) -> bool:
    sample = data[:200]
    if b"\x00" in sample:
        return False
    return True


def _is_zip(data: bytes) -> bool:
    return data[:2] == b"PK"


def _is_ooxml_xlsx(data: bytes) -> bool:
    if not _is_zip(data):
        return False
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = archive.namelist()
    except zipfile.BadZipFile:
        return False
    return any(name.startswith("xl/") for name in names)


def _zip_is_encrypted(data: bytes) -> bool:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return any(info.flag_bits & 0x1 for info in archive.infolist() if not info.is_dir())
    except zipfile.BadZipFile:
        return False


def _read_zip(data: bytes, password: str | None) -> tuple[str, bytes]:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            infos = [
                info
                for info in archive.infolist()
                if not info.is_dir()
                and not info.filename.startswith("__MACOSX")
                and not Path(info.filename).name.startswith(".")
            ]
            if not infos:
                raise ParseError("压缩包是空的。")
            encrypted = any(info.flag_bits & 0x1 for info in infos)
            if encrypted and not (password and password.strip()):
                raise ParseError("这是加密压缩包。请填写解压密码，或先在电脑上解压，再上传里面的 Excel 或 CSV。")
            candidates = [info for info in infos if Path(info.filename).suffix.lower() in {".xlsx", ".csv", ".xls"}]
            if not candidates:
                raise ParseError("压缩包里没有找到 .xlsx 或 .csv。请确认这是微信或支付宝发来的账单压缩包。")
            candidates.sort(key=lambda info: info.file_size, reverse=True)
            target = candidates[0]
            passwords: list[bytes | None]
            if password and password.strip():
                passwords = []
                for encoding in ("utf-8", "gbk"):
                    try:
                        encoded = password.encode(encoding)
                    except UnicodeEncodeError:
                        continue
                    if encoded not in passwords:
                        passwords.append(encoded)
            else:
                passwords = [None]
            last_error: Exception | None = None
            for pwd in passwords:
                try:
                    payload = archive.read(target, pwd=pwd)
                    return Path(target.filename).name, payload
                except NotImplementedError as exc:
                    raise ParseError("这个压缩包的加密方式当前读不了。请在电脑上解压后，再上传里面的 Excel 或 CSV。") from exc
                except RuntimeError as exc:
                    last_error = exc
                    continue
            if last_error is not None:
                raise ParseError("解压密码不对，或这个压缩包用了读不了的加密方式。请核对密码，或在电脑上解压后再上传。") from last_error
            raise ParseError("解压失败。请在电脑上解压后再上传 Excel 或 CSV。")
    except zipfile.BadZipFile as exc:
        raise ParseError("压缩包已损坏，打不开。") from exc
