import SwiftUI

/// Compact mobile header bar: red 「账」 seal, month stepper/picker, and iCloud/Demo pill.
struct MonthBarView: View {
    let title: String
    @ObservedObject var store: LedgerStore
    @Binding var showDataSourceSheet: Bool

    var body: some View {
        HStack(spacing: 10) {
            SealBadgeView(size: 32)

            VStack(alignment: .leading, spacing: 1) {
                Text(title)
                    .font(.system(size: 18, weight: .semibold, design: .serif))
                    .foregroundStyle(LedgerTheme.ink)
                if let exportedAt = store.snapshot?.exportedAt {
                    Text("同步于 \(LedgerFormat.isoToLocalDisplay(exportedAt))")
                        .font(.system(size: 11))
                        .foregroundStyle(LedgerTheme.muted)
                }
            }

            Spacer(minLength: 4)

            // Month switcher pill
            HStack(spacing: 2) {
                Button {
                    store.stepMonth(by: -1)
                } label: {
                    Image(systemName: "chevron.left")
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(LedgerTheme.ink)
                        .frame(width: 26, height: 28)
                }
                .accessibilityLabel("上个月")

                Menu {
                    if store.availableMonths.isEmpty {
                        Text("暂无已导入月份")
                    } else {
                        ForEach(store.availableMonths.reversed(), id: \.self) { m in
                            Button {
                                store.selectMonth(m)
                            } label: {
                                if m == store.selectedMonth {
                                    Label(LedgerFormat.monthTitle(m), systemImage: "checkmark")
                                } else {
                                    Text(LedgerFormat.monthTitle(m))
                                }
                            }
                        }
                    }
                } label: {
                    Text(LedgerFormat.monthTitle(store.selectedMonth))
                        .font(.system(size: 13, weight: .semibold))
                        .monospacedDigit()
                        .foregroundStyle(LedgerTheme.ink)
                        .padding(.horizontal, 4)
                }

                Button {
                    store.stepMonth(by: 1)
                } label: {
                    Image(systemName: "chevron.right")
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(LedgerTheme.ink)
                        .frame(width: 26, height: 28)
                }
                .accessibilityLabel("下个月")
            }
            .padding(.horizontal, 4)
            .background(
                Capsule()
                    .fill(LedgerTheme.card)
                    .overlay(Capsule().stroke(LedgerTheme.line, lineWidth: 1))
            )

            // Data source pill
            Button {
                showDataSourceSheet = true
            } label: {
                HStack(spacing: 4) {
                    Image(systemName: store.dataSource == .demo ? "sparkles" : "icloud.fill")
                        .font(.system(size: 11))
                    Text(store.dataSource.badgeLabel)
                        .font(.system(size: 12, weight: .medium))
                }
                .foregroundStyle(store.dataSource == .demo ? LedgerTheme.brass : LedgerTheme.moss)
                .padding(.horizontal, 9)
                .padding(.vertical, 6)
                .background(
                    Capsule()
                        .fill(store.dataSource == .demo ? LedgerTheme.brassSoft : LedgerTheme.mossSoft)
                )
            }
            .accessibilityLabel("数据源设置")
        }
        .padding(.horizontal, 16)
        .padding(.top, 8)
        .padding(.bottom, 6)
    }
}
