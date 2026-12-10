"""Keyword and Alipay-category suggestions. Nothing here confirms a category."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime

from app.constants import (
    ALIPAY_CATEGORY_MAP,
    DELIVERY_PLATFORMS,
    DINING_SIGNALS,
    FAILED_STATUS_HINTS,
    INTERNAL_HINTS,
    NON_MEAL_FOOD_SUBS,
)
from app.parsing import ParsedTransaction

_MEAL_EXPLICIT = (
    ("早餐", "早餐"),
    ("午餐", "午餐"),
    ("午饭", "午餐"),
    ("晚餐", "晚餐"),
    ("晚饭", "晚餐"),
)
_TIME_RE = re.compile(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})[ T](\d{1,2}):(\d{2})")


@dataclass
class Suggestion:
    category: str | None
    subcategory: str | None
    income_bucket: str | None
    refund_candidate: bool
    confidence: float = 0.0


def is_failed_status(status: str | None) -> bool:
    text = status or ""
    return any(hint in text for hint in FAILED_STATUS_HINTS)


def _blob(tx: ParsedTransaction) -> str:
    return " ".join(
        part
        for part in (
            tx.tx_type,
            tx.status,
            tx.description,
            tx.merchant,
            tx.platform_category,
            tx.remark,
            tx.fund_status,
        )
        if part
    )


# Leading/trailing whitespace to ignore on merchant names, including NBSP.
_MERCHANT_STRIP = (
    " \t\r\n\f\v"
    "\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005"
    "\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000"
)


def normalize_merchant(value: str | None) -> str:
    return (value or "").strip(_MERCHANT_STRIP)


def merchant_matches(merchant: str | None, pattern: str, match_type: str) -> bool:
    left = normalize_merchant(merchant)
    right = normalize_merchant(pattern)
    if not right:
        return False
    if match_type in {"exact", "merchant_exact"}:
        return left == right
    if match_type == "merchant_contains":
        return right in left
    return False


def is_refund_text(tx: ParsedTransaction) -> bool:
    if (tx.refunded_amount_cents or 0) > 0:
        return True
    return "退款" in _blob(tx)


def is_yuebao_income(tx: ParsedTransaction) -> bool:
    """余额宝收益：只有收入，且对方或商品说明含「余额宝」。

    不用收/付款方式判断，避免「用余额宝付款的支出」被当成余额宝收入。
    """
    if tx.direction != "in":
        return False
    return "余额宝" in (tx.merchant or "") or "余额宝" in (tx.description or "")


def suggest_income_bucket(tx: ParsedTransaction) -> str:
    if is_yuebao_income(tx):
        return "余额宝收入"
    text = _blob(tx)
    if "退款" in text or (tx.refunded_amount_cents or 0) > 0:
        return "退款或AA冲减"
    if any(hint in text for hint in INTERNAL_HINTS):
        return "内部转账/还款"
    upper = text.upper()
    if "AA" in upper:
        return "退款或AA冲减"
    return "待定"


def match_rule(tx: ParsedTransaction, rules: list[sqlite3.Row]) -> sqlite3.Row | None:
    blob = "\n".join((tx.merchant, tx.description, tx.remark))
    best: sqlite3.Row | None = None
    best_key: tuple[int, int] | None = None
    for rule in rules:
        if rule["platform"] and rule["platform"] != tx.platform:
            continue
        pattern = rule["pattern"]
        kind = rule["match_type"]
        if kind in {"exact", "merchant_exact", "merchant_contains"}:
            matched = merchant_matches(tx.merchant, pattern, kind)
        else:
            matched = pattern in blob
        if not matched:
            continue
        key = (int(rule["priority"]), len(pattern))
        if best_key is None or key > best_key:
            best = rule
            best_key = key
    return best


def _rule_confidence(rule: sqlite3.Row) -> float:
    if rule["source"] == "user":
        return 0.95
    priority = int(rule["priority"])
    if priority >= 85:
        return 0.86
    if priority >= 70:
        return 0.74
    return 0.62


def _merchant_desc(tx: ParsedTransaction) -> str:
    return f"{normalize_merchant(tx.merchant)}\n{tx.description or ''}\n{tx.remark or ''}"


def has_dining_signal(tx: ParsedTransaction) -> bool:
    text = _merchant_desc(tx)
    return any(signal in text for signal in DINING_SIGNALS)


def is_delivery_platform(tx: ParsedTransaction) -> bool:
    text = _merchant_desc(tx)
    return any(name in text for name in DELIVERY_PLATFORMS)



def is_timed_food_platform(tx: ParsedTransaction) -> bool:
    """美团、淘宝闪购先建议为食。美团闪购、饿了么不因为平台名直接算食。"""
    text = _merchant_desc(tx)
    if "淘宝闪购" in text:
        return True
    without_flash = text.replace("美团闪购", "")
    return "美团" in without_flash


def meal_from_text(tx: ParsedTransaction) -> str | None:
    text = _merchant_desc(tx)
    for needle, meal in _MEAL_EXPLICIT:
        if needle in text:
            return meal
    return None


def meal_from_time(transacted_at: str | None) -> str:
    """Map payment wall-clock time (Asia/Shanghai bill local time) to a meal slot."""
    if not transacted_at:
        return "餐饮其他"
    matched = _TIME_RE.search(transacted_at.replace("T", " "))
    if matched is None:
        try:
            when = datetime.strptime(transacted_at[:19], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return "餐饮其他"
    else:
        year, month, day, hour, minute = (int(part) for part in matched.groups())
        when = datetime(year, month, day, hour, minute)
    minutes = when.hour * 60 + when.minute
    if 5 * 60 <= minutes < 10 * 60:
        return "早餐"
    if 11 * 60 <= minutes < 14 * 60:
        return "午餐"
    if 17 * 60 <= minutes < 21 * 60:
        return "晚餐"
    return "餐饮其他"


def _apply_meal_slot(tx: ParsedTransaction, subcategory: str | None) -> str | None:
    if subcategory in NON_MEAL_FOOD_SUBS:
        return subcategory
    if subcategory not in {"早餐", "午餐", "晚餐", "餐饮其他", None}:
        return subcategory
    explicit = meal_from_text(tx)
    if explicit:
        return explicit
    return meal_from_time(tx.transacted_at)


def suggest(tx: ParsedTransaction, rules: list[sqlite3.Row]) -> Suggestion:
    refund = is_refund_text(tx)
    # 不计收支 / 微信中性交易: keep them out of 衣食住行 and income review.
    if tx.direction == "neutral":
        return Suggestion(None, None, None, False, 0.0)
    if tx.direction == "out":
        category: str | None = None
        subcategory: str | None = None
        confidence = 0.0
        hit = match_rule(tx, rules)
        if hit is not None:
            category, subcategory = hit["category"], hit["subcategory"]
            confidence = _rule_confidence(hit)
        else:
            mapped = ALIPAY_CATEGORY_MAP.get(tx.platform_category)
            if mapped:
                category, subcategory = mapped
                confidence = 0.5

        dining = has_dining_signal(tx)
        delivery = is_delivery_platform(tx)
        user_rule = hit is not None and hit["source"] == "user"
        timed_food_platform = is_timed_food_platform(tx)

        # 饿了么、美团闪购：平台名本身不算食，除非说明里有餐饮信号。
        if delivery and not dining and not timed_food_platform and category == "食":
            category, subcategory, confidence = None, None, 0.0

        if timed_food_platform and not user_rule:
            # 美团、淘宝闪购：先按付款时间建议为食，仍留在分类审核里等人确认。
            if not (category == "食" and subcategory in NON_MEAL_FOOD_SUBS):
                category = "食"
                subcategory = _apply_meal_slot(
                    tx,
                    subcategory if subcategory in {"早餐", "午餐", "晚餐", "餐饮其他"} else None,
                )
            confidence = max(confidence, 0.7)
        elif dining:
            category = "食"
            subcategory = _apply_meal_slot(tx, subcategory if subcategory in {"早餐", "午餐", "晚餐", "餐饮其他"} else None)
            confidence = max(confidence, 0.78)
        elif category == "食" and subcategory not in NON_MEAL_FOOD_SUBS:
            # Keyword hits like 豆浆/饭店: explicit meal text wins, else payment time.
            subcategory = _apply_meal_slot(tx, subcategory)

        bucket = suggest_income_bucket(tx) if refund else None
        return Suggestion(category, subcategory, bucket, refund, confidence)
    if is_yuebao_income(tx):
        return Suggestion(None, None, "余额宝收入", False, 0.95)
    return Suggestion(None, None, suggest_income_bucket(tx), refund, 0.4)
