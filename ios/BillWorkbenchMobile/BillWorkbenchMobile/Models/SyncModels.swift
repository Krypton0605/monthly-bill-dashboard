import Foundation

/// Product taxonomy matching Mac `app/constants.py`.
enum LedgerTaxonomy {
    static let majors: [String] = ["衣", "食", "住", "行", "其他"]

    static let subcategoriesByMajor: [String: [String]] = [
        "衣": ["服饰", "其他"],
        "食": ["早餐", "午餐", "晚餐", "水果", "零食", "水", "餐饮其他", "咖啡/奶茶", "其他"],
        "住": ["日用", "住房", "水费", "其他"],
        "行": ["地铁", "火车", "打车", "其他"],
        "其他": ["医疗", "学习", "数码", "话费", "转账", "其他"],
    ]

    static let incomeBuckets: [String] = [
        "外快",
        "生活费",
        "余额宝收入",
        "人情往来",
        "退款或AA冲减",
        "内部转账/还款",
        "其他",
        "待定",
    ]

    static func subcategories(for major: String) -> [String] {
        subcategoriesByMajor[major] ?? ["其他"]
    }
}

/// Top-level JSON snapshot synced between Mac and iPhone via iCloud Drive.
struct SyncSnapshot: Codable, Equatable {
    var schemaVersion: Int
    var appIdentifier: String
    var exportedAt: String
    var source: String
    var availableMonths: [String]
    var transactionCount: Int
    var transactions: [BillTransaction]

    enum CodingKeys: String, CodingKey {
        case schemaVersion = "schema_version"
        case appIdentifier = "app_identifier"
        case exportedAt = "exported_at"
        case source
        case availableMonths = "available_months"
        case transactionCount = "transaction_count"
        case transactions
    }
}

enum TxDirection: String, Codable, CaseIterable, Identifiable {
    case out
    case `in`
    case neutral

    var id: String { rawValue }
}

/// Single bill transaction record with stable `id`, `updatedAt`, and `deleted`
/// for Last-Write-Wins bidirectional sync.
struct BillTransaction: Codable, Identifiable, Equatable, Hashable {
    let id: String
    let localId: Int
    let createdAt: String
    var updatedAt: String
    var categoryUpdatedAt: String?
    var noteUpdatedAt: String?
    var refundUpdatedAt: String?
    var deletedUpdatedAt: String?
    var deleted: Bool

    let platform: String
    let platformLabel: String
    let transactedAt: String
    let month: String
    let date: String
    let time: String

    let merchant: String
    let description: String
    let amountCents: Int
    var netCents: Int
    let direction: TxDirection
    let directionLabel: String
    let countsAsSpending: Bool
    var isOffsetRefundIncome: Bool

    let status: String
    let paymentMethod: String
    let orderId: String
    let merchantOrderId: String

    var confirmedCategory: String?
    var confirmedSubcategory: String?
    var suggestedCategory: String?
    var suggestedSubcategory: String?
    var effectiveCategory: String?
    var effectiveSubcategory: String?

    var confirmedIncomeBucket: String?
    var suggestedIncomeBucket: String?
    var effectiveIncomeBucket: String?

    var refundStatus: String
    var refundOffsetCents: Int
    var folded: Bool
    let crossPlatform: Bool
    let remark: String
    var userNote: String

    enum CodingKeys: String, CodingKey {
        case id
        case localId = "local_id"
        case createdAt = "created_at"
        case updatedAt = "updated_at"
        case categoryUpdatedAt = "category_updated_at"
        case noteUpdatedAt = "note_updated_at"
        case refundUpdatedAt = "refund_updated_at"
        case deletedUpdatedAt = "deleted_updated_at"
        case deleted
        case platform
        case platformLabel = "platform_label"
        case transactedAt = "transacted_at"
        case month
        case date
        case time
        case merchant
        case description
        case amountCents = "amount_cents"
        case netCents = "net_cents"
        case direction
        case directionLabel = "direction_label"
        case countsAsSpending = "counts_as_spending"
        case isOffsetRefundIncome = "is_offset_refund_income"
        case status
        case paymentMethod = "payment_method"
        case orderId = "order_id"
        case merchantOrderId = "merchant_order_id"
        case confirmedCategory = "confirmed_category"
        case confirmedSubcategory = "confirmed_subcategory"
        case suggestedCategory = "suggested_category"
        case suggestedSubcategory = "suggested_subcategory"
        case effectiveCategory = "effective_category"
        case effectiveSubcategory = "effective_subcategory"
        case confirmedIncomeBucket = "confirmed_income_bucket"
        case suggestedIncomeBucket = "suggested_income_bucket"
        case effectiveIncomeBucket = "effective_income_bucket"
        case refundStatus = "refund_status"
        case refundOffsetCents = "refund_offset_cents"
        case folded
        case crossPlatform = "cross_platform"
        case remark
        case userNote = "user_note"
    }

    var displayMerchant: String {
        merchant.isEmpty ? (description.isEmpty ? "（无商户）" : description) : merchant
    }

    var displayCategoryBadge: String {
        switch direction {
        case .out:
            let major = effectiveCategory ?? "未分类"
            if major == "未分类" { return "未分类" }
            if let sub = effectiveSubcategory, !sub.isEmpty, sub != major {
                return "\(major) · \(sub)"
            }
            return major
        case .in:
            return effectiveIncomeBucket ?? "待定"
        case .neutral:
            return directionLabel
        }
    }

    var isConfirmedCategory: Bool {
        switch direction {
        case .out: return confirmedCategory != nil
        case .in: return confirmedIncomeBucket != nil
        case .neutral: return true
        }
    }

    var suggestedBadgeText: String? {
        switch direction {
        case .out:
            guard !isConfirmedCategory, let cat = suggestedCategory else { return nil }
            if let sub = suggestedSubcategory, !sub.isEmpty {
                return "\(cat) · \(sub)"
            }
            return cat
        case .in:
            guard !isConfirmedCategory, let bucket = suggestedIncomeBucket, !bucket.isEmpty else { return nil }
            return bucket
        case .neutral:
            return nil
        }
    }

    var statusTagText: String? {
        if direction == .out && !countsAsSpending {
            return "未计入"
        }
        if direction == .in && isOffsetRefundIncome {
            return "退款冲减"
        }
        if direction == .out && refundOffsetCents > 0 {
            if refundOffsetCents >= amountCents {
                return "已全额退款"
            }
            return "已退 ¥\(LedgerFormat.yuan(refundOffsetCents))"
        }
        return nil
    }
}

struct SubcategoryTotal: Identifiable, Equatable {
    var id: String { "\(major)/\(name)" }
    let major: String
    let name: String
    let cents: Int
    let count: Int
}

struct CategoryTotal: Identifiable, Equatable {
    var id: String { name }
    let name: String
    let cents: Int
    let count: Int
    let ratio: Double
    let subcategories: [SubcategoryTotal]
}

struct DayAggregate: Identifiable, Equatable {
    var id: String { date }
    let date: String
    let dayNumber: Int
    let spendingCents: Int
    let sideIncomeCents: Int
    let count: Int
}

struct MonthSummary: Equatable {
    let month: String
    let spendingCents: Int
    let sideIncomeCents: Int
    let yuebaoIncomeCents: Int
    let transactionCount: Int
    let categories: [CategoryTotal]
    let days: [DayAggregate]
    let maxDailySpendCents: Int
}

enum DirectionFilter: String, CaseIterable, Identifiable {
    case all = "全部"
    case out = "支出"
    case `in` = "收入"

    var id: String { rawValue }
}

enum PlatformFilter: String, CaseIterable, Identifiable {
    case all = "全部平台"
    case wechat = "微信"
    case alipay = "支付宝"

    var id: String { rawValue }
}

enum DataSourceMode: Equatable {
    case demo
    case iCloudFile(name: String)

    var badgeLabel: String {
        switch self {
        case .demo: return "示例数据"
        case .iCloudFile: return "iCloud"
        }
    }
}
