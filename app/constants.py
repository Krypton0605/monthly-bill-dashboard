"""Agreed taxonomy and conservative keyword suggestions.

Major categories and subcategories are the product contract. Income buckets
stay unconfirmed until a later review step writes confirmed_income_bucket.
"""

from __future__ import annotations

MAJORS: tuple[str, ...] = ("衣", "食", "住", "行", "其他")
UNCATEGORIZED = "未分类"

SUBCATEGORIES: tuple[str, ...] = (
    "服饰",
    "早餐",
    "午餐",
    "晚餐",
    "水果",
    "零食",
    "水",
    "餐饮其他",
    "咖啡/奶茶",
    "日用",
    "住房",
    "水费",
    "地铁",
    "火车",
    "打车",
    "医疗",
    "学习",
    "数码",
    "话费",
    "转账",
    "其他",
)

SUB_TO_MAJOR: dict[str, str] = {
    "服饰": "衣",
    "早餐": "食",
    "午餐": "食",
    "晚餐": "食",
    "水果": "食",
    "零食": "食",
    "水": "食",
    "餐饮其他": "食",
    "咖啡/奶茶": "食",
    "日用": "住",
    "住房": "住",
    "水费": "住",
    "地铁": "行",
    "火车": "行",
    "打车": "行",
    "医疗": "其他",
    "学习": "其他",
    "数码": "其他",
    "话费": "其他",
    "转账": "其他",
    "其他": "其他",
}

# 「行」没有统称细分，不设默认小类；无效小类在图表里回落到未分类。
DEFAULT_SUB: dict[str, str] = {
    "衣": "服饰",
    "食": "餐饮其他",
    "住": "住房",
    "其他": "其他",
}

# Dropdown order. 「其他」 appears under every major and can be replaced by typed text.
SUBCATEGORY_CHOICES: tuple[tuple[str, str], ...] = (
    ("服饰", "衣"),
    ("其他", "衣"),
    ("早餐", "食"),
    ("午餐", "食"),
    ("晚餐", "食"),
    ("水果", "食"),
    ("零食", "食"),
    ("水", "食"),
    ("餐饮其他", "食"),
    ("咖啡/奶茶", "食"),
    ("其他", "食"),
    ("日用", "住"),
    ("住房", "住"),
    ("水费", "住"),
    ("其他", "住"),
    ("地铁", "行"),
    ("火车", "行"),
    ("打车", "行"),
    ("其他", "行"),
    ("医疗", "其他"),
    ("学习", "其他"),
    ("数码", "其他"),
    ("话费", "其他"),
    ("转账", "其他"),
    ("其他", "其他"),
)

CUSTOM_SUBCATEGORY_MAX = 30
OBSOLETE_SUBCATEGORIES: frozenset[str] = frozenset({"交通"})


def is_allowed_subcategory(category: str | None, subcategory: str | None) -> bool:
    """Preset小类 must match its major. 「其他」 and typed custom小类 are allowed under every major."""
    if category not in MAJORS:
        return False
    text = (subcategory or "").strip()
    if not text or len(text) > CUSTOM_SUBCATEGORY_MAX:
        return False
    if text in OBSOLETE_SUBCATEGORIES:
        return False
    if text == "其他":
        return True
    preset_major = SUB_TO_MAJOR.get(text)
    if preset_major is None:
        return True
    return preset_major == category

INCOME_BUCKETS: tuple[str, ...] = (
    "待定",
    "人情往来",
    "退款或AA冲减",
    "外快",
    "生活费",
    "余额宝收入",
    "内部转账/还款",
    "其他",
)

# (pattern, category, subcategory, priority[, match_type]).
# Default match_type is contains, against merchant + description + remark.
# merchant_exact / merchant_contains only look at the merchant name
# after trimming ordinary and Unicode spaces (including NBSP).
BUILTIN_RULES: tuple[tuple, ...] = (
    ("早餐", "食", "早餐", 90),
    ("包子", "食", "早餐", 90),
    ("豆浆", "食", "早餐", 90),
    ("油条", "食", "早餐", 90),
    ("煎饼", "食", "早餐", 90),
    ("粥", "食", "早餐", 80),
    ("午餐", "食", "午餐", 90),
    ("午饭", "食", "午餐", 90),
    ("盖浇饭", "食", "午餐", 90),
    ("晚餐", "食", "晚餐", 90),
    ("晚饭", "食", "晚餐", 90),
    ("水果", "食", "水果", 90),
    ("零食", "食", "零食", 85),
    ("奶茶", "食", "咖啡/奶茶", 85),
    ("瑞幸", "食", "咖啡/奶茶", 85),
    ("星巴克", "食", "咖啡/奶茶", 85),
    ("咖啡", "食", "咖啡/奶茶", 70),
    # 不要用裸词「水」：会误伤「水果」「水费」。
    ("矿泉水", "食", "水", 85),
    ("饮用水", "食", "水", 85),
    ("瓶装水", "食", "水", 85),
    ("纯净水", "食", "水", 85),
    ("沙县", "食", "餐饮其他", 60),
    ("小吃", "食", "餐饮其他", 55),
    ("饭店", "食", "餐饮其他", 55),
    ("餐厅", "食", "餐饮其他", 55),
    ("食堂", "食", "餐饮其他", 55),
    ("面馆", "食", "餐饮其他", 55),
    ("肯德基", "食", "餐饮其他", 55),
    ("麦当劳", "食", "餐饮其他", 55),
    ("优衣库", "衣", "服饰", 70),
    ("服饰", "衣", "服饰", 70),
    ("服装", "衣", "服饰", 70),
    ("围巾", "衣", "服饰", 70),
    ("水费", "住", "水费", 95),
    ("房租", "住", "住房", 70),
    ("电费", "住", "住房", 70),
    ("燃气", "住", "住房", 70),
    ("物业", "住", "住房", 70),
    ("超市", "住", "日用", 70),
    ("永辉", "住", "日用", 70),
    ("洗衣液", "住", "日用", 70),
    ("纸巾", "住", "日用", 70),
    ("地铁", "行", "地铁", 80),
    ("高铁", "行", "火车", 80),
    ("火车", "行", "火车", 80),
    ("列车", "行", "火车", 80),
    ("动车", "行", "火车", 75),
    ("滴滴", "行", "打车", 80),
    ("打车", "行", "打车", 80),
    ("出租车", "行", "打车", 80),
    ("网约车", "行", "打车", 80),
    ("上海公共交通卡股份有限公司", "行", "地铁", 100, "merchant_exact"),
    ("高德打车", "行", "打车", 100, "merchant_contains"),
    ("中铁网络", "行", "火车", 100, "merchant_contains"),
    ("中国移动", "其他", "话费", 100),
    ("医院", "其他", "医疗", 70),
    ("药店", "其他", "医疗", 70),
    ("挂号", "其他", "医疗", 70),
    ("门诊", "其他", "医疗", 70),
    ("书店", "其他", "学习", 70),
    ("教材", "其他", "学习", 70),
    ("课程", "其他", "学习", 70),
    ("培训", "其他", "学习", 70),
    ("数码", "其他", "数码", 70),
    ("数据线", "其他", "数码", 70),
    ("Apple Store", "其他", "数码", 95, "merchant_contains"),
    ("Apple", "其他", "数码", 90, "merchant_contains"),
    ("苹果店", "其他", "数码", 90, "merchant_contains"),
    ("苹果公司", "其他", "数码", 90, "merchant_contains"),
    ("苹果官网", "其他", "数码", 90, "merchant_contains"),
)

# Stable dining signals for 正餐 (merchant or description). Not a bare「餐」.
DINING_SIGNALS: tuple[str, ...] = (
    "餐饮有限公司",
    "餐饮公司",
    "餐厅",
    "寿司郎",
    "火锅",
    "烧烤",
    "烤肉",
    "烤鱼",
    "小龙虾",
    "麻辣烫",
    "冒菜",
    "串串",
    "日料",
    "料理",
    "披萨",
    "汉堡",
    "拉面",
    "面馆",
    "饭店",
    "酒楼",
    "食堂",
    "自助餐",
    "盖浇饭",
    "沙县",
    "肯德基",
    "麦当劳",
)

# Delivery platforms: never map the platform name alone to 食.
DELIVERY_PLATFORMS: tuple[str, ...] = (
    "淘宝闪购",
    "美团闪购",
    "饿了么",
    "美团",
)

# Food subcategories that are not meals; never re-slot by payment time.
NON_MEAL_FOOD_SUBS: frozenset[str] = frozenset({"水果", "零食", "水", "咖啡/奶茶"})

# Alipay's own 交易分类, used only when no keyword hits.
# 交通出行 / 爱车养车 deliberately omitted: no catch-all「交通」subcategory.
ALIPAY_CATEGORY_MAP: dict[str, tuple[str, str]] = {
    "餐饮美食": ("食", "餐饮其他"),
    "日用百货": ("住", "日用"),
    "服饰装扮": ("衣", "服饰"),
    "住房物业": ("住", "住房"),
    "家居家装": ("住", "住房"),
    "酒店旅游": ("住", "住房"),
    "医疗健康": ("其他", "医疗"),
    "教育培训": ("其他", "学习"),
    "数码电器": ("其他", "数码"),
    "文化休闲": ("其他", "其他"),
    "运动户外": ("其他", "其他"),
    "美容美发": ("其他", "其他"),
    "母婴亲子": ("其他", "其他"),
    "充值缴费": ("其他", "其他"),
    "商业服务": ("其他", "其他"),
    "公益": ("其他", "其他"),
    "保险": ("其他", "其他"),
    "其他": ("其他", "其他"),
}

INTERNAL_HINTS: tuple[str, ...] = (
    "还款",
    "花呗",
    "借呗",
    "信用卡",
    "零钱通",
    "余额宝",
    "提现",
    "充值",
    "理财",
)

# Same amount, other platform, within this many seconds: flag, never delete.
CROSS_PLATFORM_WINDOW_SECONDS = 180

FAILED_STATUS_HINTS: tuple[str, ...] = (
    "交易关闭",
    "支付失败",
    "待付款",
    "等待付款",
    "未付款",
)

PLATFORM_LABELS = {"wechat": "微信", "alipay": "支付宝"}
DIRECTION_LABELS = {"out": "支出", "in": "收入", "neutral": "不计收支"}
