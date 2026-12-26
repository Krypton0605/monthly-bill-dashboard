import Charts
import SwiftUI

/// Tab 1: 总览 — monthly net spending, confirmed side/yuebao income,
/// category donut chart + breakdown list, and daily trend bar chart.
struct OverviewView: View {
    @ObservedObject var store: LedgerStore
    @Binding var showDataSourceSheet: Bool

    @State private var selectedCategory: CategoryTotal?
    @State private var selectedTx: BillTransaction?

    private var summary: MonthSummary {
        store.monthSummary(for: store.selectedMonth)
    }

    private var nonZeroCategories: [CategoryTotal] {
        summary.categories.filter { $0.cents > 0 }
    }

    var body: some View {
        VStack(spacing: 0) {
            MonthBarView(title: "总览", store: store, showDataSourceSheet: $showDataSourceSheet)

            ScrollView {
                VStack(spacing: 14) {
                    heroSummaryCard
                    categoryBreakdownCard
                    dailyTrendCard

                    Text("口径：支出净额已扣减已确认退款；未确认分类归入「未分类」；外快仅统计已确认流水。")
                        .font(.system(size: 11.5))
                        .foregroundStyle(LedgerTheme.muted)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.horizontal, 4)
                        .padding(.bottom, 12)
                }
                .padding(.horizontal, 16)
                .padding(.top, 8)
            }
            .refreshable {
                store.refreshCurrentSource()
            }
        }
        .background(LedgerTheme.backgroundGradient.ignoresSafeArea())
        .sheet(item: $selectedCategory) { category in
            CategoryDrilldownSheet(
                month: store.selectedMonth,
                category: category,
                orders: store.orders(month: store.selectedMonth, category: category.name),
                onSelectTx: { tx in
                    selectedCategory = nil
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) {
                        selectedTx = tx
                    }
                }
            )
            .presentationDetents([.medium, .large])
        }
        .sheet(item: $selectedTx) { tx in
            TransactionDetailSheet(txId: tx.id, store: store)
                .presentationDetents([.medium, .large])
        }
    }

    // MARK: - Hero Card

    private var heroSummaryCard: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(alignment: .firstTextBaseline) {
                Text("本月净支出")
                    .font(.system(size: 13, weight: .medium))
                    .foregroundStyle(LedgerTheme.muted)
                Spacer()
                Text("共 \(summary.transactionCount) 笔流水")
                    .font(.system(size: 12))
                    .foregroundStyle(LedgerTheme.muted)
            }

            HStack(alignment: .firstTextBaseline, spacing: 4) {
                Text("¥")
                    .font(.system(size: 20, weight: .semibold))
                    .foregroundStyle(LedgerTheme.seal)
                Text(LedgerFormat.yuan(summary.spendingCents))
                    .font(.system(size: 34, weight: .bold, design: .rounded))
                    .monospacedDigit()
                    .foregroundStyle(LedgerTheme.seal)
            }

            Divider().overlay(LedgerTheme.divider)

            HStack(spacing: 12) {
                metricBox(
                    title: "已确认外快",
                    amount: summary.sideIncomeCents,
                    color: LedgerTheme.moss
                )
                metricBox(
                    title: "余额宝收入",
                    amount: summary.yuebaoIncomeCents,
                    color: LedgerTheme.brass
                )
            }
        }
        .ledgerCard()
    }

    private func metricBox(title: String, amount: Int, color: Color) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(title)
                .font(.system(size: 11.5))
                .foregroundStyle(LedgerTheme.muted)
            Text("¥\(LedgerFormat.yuan(amount))")
                .font(.system(size: 16, weight: .semibold, design: .rounded))
                .monospacedDigit()
                .foregroundStyle(amount > 0 ? color : LedgerTheme.muted)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, 12)
        .padding(.vertical, 9)
        .background(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .fill(LedgerTheme.cardSubtle)
        )
    }

    // MARK: - Category Breakdown Card

    private var categoryBreakdownCard: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                Text("衣食住行构成")
                    .font(.system(size: 17, weight: .semibold, design: .serif))
                    .foregroundStyle(LedgerTheme.ink)
                Spacer()
                Text("点分类看小类")
                    .font(.system(size: 11.5))
                    .foregroundStyle(LedgerTheme.muted)
            }

            if nonZeroCategories.isEmpty {
                emptyBlock("这个月还没有支出记录")
            } else {
                // Donut Chart
                ZStack {
                    Chart(nonZeroCategories) { item in
                        SectorMark(
                            angle: .value("金额", item.cents),
                            innerRadius: .ratio(0.60),
                            angularInset: 2
                        )
                        .cornerRadius(4)
                        .foregroundStyle(LedgerTheme.categoryColor(item.name))
                    }
                    .frame(height: 190)

                    VStack(spacing: 2) {
                        Text("净支出")
                            .font(.system(size: 11))
                            .foregroundStyle(LedgerTheme.muted)
                        Text("¥\(LedgerFormat.yuan(summary.spendingCents))")
                            .font(.system(size: 16, weight: .bold, design: .rounded))
                            .monospacedDigit()
                            .foregroundStyle(LedgerTheme.ink)
                    }
                }
                .padding(.vertical, 4)

                // Category rows with progress bar
                VStack(spacing: 10) {
                    ForEach(summary.categories) { item in
                        Button {
                            if item.cents > 0 {
                                selectedCategory = item
                            }
                        } label: {
                            categoryRow(item)
                        }
                        .buttonStyle(.plain)
                        .disabled(item.cents == 0)
                    }
                }
            }
        }
        .ledgerCard()
    }

    private func categoryRow(_ item: CategoryTotal) -> some View {
        VStack(spacing: 5) {
            HStack(spacing: 8) {
                Circle()
                    .fill(LedgerTheme.categoryColor(item.name))
                    .frame(width: 9, height: 9)
                Text(item.name)
                    .font(.system(size: 14.5, weight: .medium))
                    .foregroundStyle(item.cents > 0 ? LedgerTheme.ink : LedgerTheme.muted)
                if item.count > 0 {
                    Text("\(item.count)笔")
                        .font(.system(size: 11.5))
                        .foregroundStyle(LedgerTheme.muted)
                }
                Spacer()
                Text(String(format: "%.1f%%", item.ratio * 100))
                    .font(.system(size: 12))
                    .monospacedDigit()
                    .foregroundStyle(LedgerTheme.muted)
                Text("¥\(LedgerFormat.yuan(item.cents))")
                    .font(.system(size: 14.5, weight: .semibold))
                    .monospacedDigit()
                    .foregroundStyle(item.cents > 0 ? LedgerTheme.ink : LedgerTheme.muted)
                    .frame(minWidth: 74, alignment: .trailing)
                if item.cents > 0 {
                    Image(systemName: "chevron.right")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(LedgerTheme.muted.opacity(0.6))
                }
            }

            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule()
                        .fill(LedgerTheme.paper)
                        .frame(height: 5)
                    Capsule()
                        .fill(LedgerTheme.categoryColor(item.name))
                        .frame(width: max(item.cents > 0 ? 4 : 0, geo.size.width * item.ratio), height: 5)
                }
            }
            .frame(height: 5)
        }
    }

    // MARK: - Daily Trend Card

    private var dailyTrendCard: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text("每日支出趋势")
                    .font(.system(size: 17, weight: .semibold, design: .serif))
                    .foregroundStyle(LedgerTheme.ink)
                Spacer()
                if summary.maxDailySpendCents > 0 {
                    Text("单日最高 ¥\(LedgerFormat.yuan(summary.maxDailySpendCents))")
                        .font(.system(size: 11.5))
                        .monospacedDigit()
                        .foregroundStyle(LedgerTheme.muted)
                }
            }

            if summary.maxDailySpendCents == 0 {
                emptyBlock("暂无每日支出数据")
            } else {
                Chart(summary.days) { day in
                    BarMark(
                        x: .value("日", day.dayNumber),
                        y: .value("支出", Double(day.spendingCents) / 100.0)
                    )
                    .foregroundStyle(LedgerTheme.seal.gradient)
                    .cornerRadius(3)
                }
                .chartXAxis {
                    AxisMarks(values: [1, 5, 10, 15, 20, 25, summary.days.count]) { val in
                        AxisValueLabel {
                            if let d = val.as(Int.self) {
                                Text("\(d)日")
                                    .font(.system(size: 10))
                                    .foregroundStyle(LedgerTheme.muted)
                            }
                        }
                    }
                }
                .chartYAxis {
                    AxisMarks(position: .leading, values: .automatic(desiredCount: 3)) { val in
                        AxisGridLine(stroke: StrokeStyle(lineWidth: 0.5, dash: [3]))
                            .foregroundStyle(LedgerTheme.line)
                        AxisValueLabel {
                            if let v = val.as(Double.self) {
                                Text("¥\(Int(v))")
                                    .font(.system(size: 10))
                                    .foregroundStyle(LedgerTheme.muted)
                            }
                        }
                    }
                }
                .frame(height: 145)
            }
        }
        .ledgerCard()
    }

    private func emptyBlock(_ text: String) -> some View {
        Text(text)
            .font(.system(size: 13.5))
            .foregroundStyle(LedgerTheme.muted)
            .frame(maxWidth: .infinity)
            .padding(.vertical, 28)
    }
}

/// Sheet showing subcategories and orders for a tapped major category.
private struct CategoryDrilldownSheet: View {
    let month: String
    let category: CategoryTotal
    let orders: [BillTransaction]
    let onSelectTx: (BillTransaction) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var selectedSub: String? = nil

    private var visibleOrders: [BillTransaction] {
        guard let sub = selectedSub else { return orders }
        return orders.filter { ($0.effectiveSubcategory ?? "其他") == sub }
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    // Subcategory chips
                    if category.subcategories.count > 1 {
                        ScrollView(.horizontal, showsIndicators: false) {
                            HStack(spacing: 8) {
                                subChip(title: "全部 (\(orders.count))", isOn: selectedSub == nil) {
                                    selectedSub = nil
                                }
                                ForEach(category.subcategories) { sub in
                                    subChip(
                                        title: "\(sub.name) ¥\(LedgerFormat.yuan(sub.cents, compact: true))",
                                        isOn: selectedSub == sub.name
                                    ) {
                                        selectedSub = (selectedSub == sub.name) ? nil : sub.name
                                    }
                                }
                            }
                            .padding(.horizontal, 16)
                        }
                        .padding(.horizontal, -16)
                    }

                    // Orders list
                    VStack(spacing: 0) {
                        ForEach(Array(visibleOrders.enumerated()), id: \.element.id) { idx, tx in
                            Button {
                                onSelectTx(tx)
                            } label: {
                                TransactionRowView(tx: tx, showDate: true)
                            }
                            .buttonStyle(.plain)

                            if idx < visibleOrders.count - 1 {
                                Divider().overlay(LedgerTheme.divider)
                            }
                        }
                    }
                    .ledgerCard(padding: 14)
                }
                .padding(16)
            }
            .background(LedgerTheme.backgroundGradient.ignoresSafeArea())
            .navigationTitle("\(LedgerFormat.monthTitle(month)) · \(category.name)")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("关闭") { dismiss() }
                        .foregroundStyle(LedgerTheme.seal)
                }
            }
        }
    }

    private func subChip(title: String, isOn: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title)
                .font(.system(size: 12.5, weight: .medium))
                .foregroundStyle(isOn ? Color(hex: 0xF8EFE4) : LedgerTheme.ink)
                .padding(.horizontal, 11)
                .padding(.vertical, 6)
                .background(
                    Capsule()
                        .fill(isOn ? LedgerTheme.ink : LedgerTheme.card)
                        .overlay(Capsule().stroke(isOn ? LedgerTheme.ink : LedgerTheme.line, lineWidth: 1))
                )
        }
        .buttonStyle(.plain)
    }
}
