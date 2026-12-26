import SwiftUI

/// Visual tokens matching the Mac workbench (cream paper, seal red, warm cards).
enum LedgerTheme {
    // Core surfaces
    static let paper = Color(hex: 0xEFE6D4)
    static let paperTop = Color(hex: 0xF3EADC)
    static let paperDeep = Color(hex: 0xE6D9C2)
    static let card = Color(hex: 0xFBF6EC)
    static let cardSubtle = Color(hex: 0xF7F1E6)

    // Ink & borders
    static let ink = Color(hex: 0x241C15)
    static let muted = Color(hex: 0x6F6256)
    static let line = Color(hex: 0xDDCFB8)
    static let divider = Color(hex: 0xEADFCA)

    // Accents
    static let seal = Color(hex: 0x9C2F2F)
    static let sealSoft = Color(hex: 0xF6E0DC)
    static let moss = Color(hex: 0x2B6A4A)
    static let mossSoft = Color(hex: 0xE5F2EA)
    static let brass = Color(hex: 0x9A6B2F)
    static let brassSoft = Color(hex: 0xF6E4C4)

    // Calendar heat-map tints (matching Mac mini-calendar)
    static let spendLow = Color(hex: 0xFAF1EC)
    static let spendMid = Color(hex: 0xF4E1D8)
    static let spendHigh = Color(hex: 0xECC9BC)
    static let spendHighText = Color(hex: 0x7F1F1F)

    static let backgroundGradient = LinearGradient(
        colors: [paperTop, paper, Color(hex: 0xE9DECC)],
        startPoint: .top,
        endPoint: .bottom
    )

    static let majorOrder: [String] = ["衣", "食", "住", "行", "其他", "未分类"]

    static func categoryColor(_ category: String) -> Color {
        switch category {
        case "衣": return Color(hex: 0xC4552A)
        case "食": return Color(hex: 0xC4892A)
        case "住": return Color(hex: 0x2F6B52)
        case "行": return Color(hex: 0x2C5F8A)
        case "其他": return Color(hex: 0x8D735B)
        default: return Color(hex: 0xA33B3B) // 未分类
        }
    }

    static func heatColor(cents: Int, maxCents: Int) -> Color {
        guard cents > 0 else { return cardSubtle }
        let ratio = maxCents > 0 ? Double(cents) / Double(maxCents) : 0
        if ratio >= 0.65 || cents >= 30000 {
            return spendHigh
        } else if ratio >= 0.25 || cents >= 8000 {
            return spendMid
        } else {
            return spendLow
        }
    }
}

extension Color {
    init(hex: UInt32, alpha: Double = 1.0) {
        let r = Double((hex >> 16) & 0xFF) / 255.0
        let g = Double((hex >> 8) & 0xFF) / 255.0
        let b = Double(hex & 0xFF) / 255.0
        self.init(.sRGB, red: r, green: g, blue: b, opacity: alpha)
    }
}

/// Shared card styling: warm cream surface, hairline border, gentle warm shadow.
struct LedgerCardModifier: ViewModifier {
    var padding: CGFloat = 16
    var cornerRadius: CGFloat = 16

    func body(content: Content) -> some View {
        content
            .padding(padding)
            .background(
                RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
                    .fill(LedgerTheme.card)
            )
            .overlay(
                RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
                    .stroke(LedgerTheme.line, lineWidth: 1)
            )
            .shadow(color: Color(hex: 0x3C2814, alpha: 0.06), radius: 12, x: 0, y: 6)
    }
}

extension View {
    func ledgerCard(padding: CGFloat = 16, cornerRadius: CGFloat = 16) -> some View {
        modifier(LedgerCardModifier(padding: padding, cornerRadius: cornerRadius))
    }
}

/// Rotated red 「账」 seal badge mirroring the Mac workbench brand mark.
struct SealBadgeView: View {
    var size: CGFloat = 34

    var body: some View {
        Text("账")
            .font(.system(size: size * 0.54, weight: .semibold, design: .serif))
            .foregroundStyle(Color(hex: 0xF8EFE4))
            .frame(width: size, height: size)
            .background(
                RoundedRectangle(cornerRadius: size * 0.16, style: .continuous)
                    .fill(LedgerTheme.seal)
            )
            .overlay(
                RoundedRectangle(cornerRadius: size * 0.16, style: .continuous)
                    .stroke(Color(hex: 0xF8EFE4, alpha: 0.35), lineWidth: 1.5)
                    .padding(2.5)
            )
            .rotationEffect(.degrees(-7))
            .accessibilityHidden(true)
    }
}

/// Money & date formatting helpers.
enum LedgerFormat {
    static func yuan(_ cents: Int, showSign: Bool = false, compact: Bool = false) -> String {
        let sign: String
        if cents < 0 {
            sign = "-"
        } else if showSign && cents > 0 {
            sign = "+"
        } else {
            sign = ""
        }
        let absVal = abs(cents)
        if compact && absVal >= 100000 {
            // e.g. 1234.50 -> 1.2k for tiny calendar cells
            let k = Double(absVal) / 100000.0
            return String(format: "%@%.1fk", sign, k)
        }
        let whole = absVal / 100
        let frac = absVal % 100
        if compact && frac == 0 {
            return "\(sign)\(whole)"
        }
        let formatter = NumberFormatter()
        formatter.numberStyle = .decimal
        let wholeStr = formatter.string(from: NSNumber(value: whole)) ?? "\(whole)"
        return String(format: "%@%@.%02d", sign, wholeStr, frac)
    }

    static func monthTitle(_ month: String) -> String {
        let parts = month.split(separator: "-")
        guard parts.count == 2, let m = Int(parts[1]) else { return month }
        return "\(parts[0])年\(m)月"
    }

    static func shortDateTitle(_ dateString: String) -> String {
        let parts = dateString.split(separator: "-")
        guard parts.count == 3, let m = Int(parts[1]), let d = Int(parts[2]) else {
            return dateString
        }
        if let weekday = weekdayChinese(for: dateString) {
            return "\(m)月\(d)日 周\(weekday)"
        }
        return "\(m)月\(d)日"
    }

    static func weekdayChinese(for dateString: String) -> String? {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.dateFormat = "yyyy-MM-dd"
        guard let date = formatter.date(from: dateString) else { return nil }
        let idx = Calendar(identifier: .gregorian).component(.weekday, from: date) - 1
        let labels = ["日", "一", "二", "三", "四", "五", "六"]
        guard idx >= 0 && idx < labels.count else { return nil }
        return labels[idx]
    }

    static func isoToLocalDisplay(_ iso: String) -> String {
        let parser = ISO8601DateFormatter()
        parser.formatOptions = [.withInternetDateTime]
        guard let date = parser.date(from: iso) else { return iso }
        let out = DateFormatter()
        out.locale = Locale(identifier: "zh_CN")
        out.dateFormat = "MM-dd HH:mm"
        return out.string(from: date)
    }
}
