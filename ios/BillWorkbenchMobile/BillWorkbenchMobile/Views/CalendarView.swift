import SwiftUI

/// Tab 3: 日历 — portrait monthly calendar grid (Sun–Sat) with heat-map spend tinting
/// and inline selected-day transaction list right below.
struct CalendarView: View {
    @ObservedObject var store: LedgerStore
    @Binding var showDataSourceSheet: Bool

    @State private var selectedTx: BillTransaction? = nil

    private let weekdays = ["日", "一", "二", "三", "四", "五", "六"]
    private let columns = Array(repeating: GridItem(.flexible(), spacing: 5), count: 7)

    private var summary: MonthSummary {
        store.monthSummary(for: store.selectedMonth)
    }

    private var leadingPads: Int {
        LedgerStore.firstWeekdayOffset(in: store.selectedMonth)
    }

    private var selectedDayItems: [BillTransaction] {
        store.transactions(forDate: store.selectedCalendarDate)
    }

    private var selectedDayAggregate: DayAggregate? {
        summary.days.first { $0.date == store.selectedCalendarDate }
    }

    var body: some View {
        VStack(spacing: 0) {
            MonthBarView(title: "日历", store: store, showDataSourceSheet: $showDataSourceSheet)

            ScrollView {
                VStack(spacing: 14) {
                    calendarCard
                    selectedDayCard
                }
                .padding(.horizontal, 16)
                .padding(.top, 8)
                .padding(.bottom, 20)
            }
            .refreshable {
                store.refreshCurrentSource()
            }
        }
        .background(LedgerTheme.backgroundGradient.ignoresSafeArea())
        .onAppear {
            store.syncDefaultCalendarDate()
        }
        .sheet(item: $selectedTx) { tx in
            TransactionDetailSheet(txId: tx.id, store: store)
                .presentationDetents([.medium, .large])
        }
    }

    // MARK: - Calendar Grid Card

    private var calendarCard: some View {
        VStack(spacing: 10) {
            // Legend row
            HStack(spacing: 14) {
                HStack(spacing: 5) {
                    Circle().fill(LedgerTheme.seal).frame(width: 7, height: 7)
                    Text("当天净支出")
                }
                HStack(spacing: 5) {
                    Circle().fill(LedgerTheme.moss).frame(width: 7, height: 7)
                    Text("有已确认外快")
                }
                Spacer()
                Text("净支 ¥\(LedgerFormat.yuan(summary.spendingCents))")
                    .monospacedDigit()
                    .foregroundStyle(LedgerTheme.ink)
                    .fontWeight(.medium)
            }
            .font(.system(size: 11.5))
            .foregroundStyle(LedgerTheme.muted)

            // Weekday header
            LazyVGrid(columns: columns, spacing: 5) {
                ForEach(weekdays, id: \.self) { label in
                    Text(label)
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundStyle(LedgerTheme.muted)
                        .frame(maxWidth: .infinity)
                        .padding(.bottom, 2)
                }

                // Leading empty slots
                ForEach(0..<leadingPads, id: \.self) { idx in
                    Color.clear
                        .frame(height: 52)
                        .id("pad-\(idx)")
                }

                // Day cells
                ForEach(summary.days) { day in
                    dayCell(day)
                }
            }
        }
        .ledgerCard(padding: 12)
    }

    private func dayCell(_ day: DayAggregate) -> some View {
        let isSelected = (day.date == store.selectedCalendarDate)
        let hasActivity = day.count > 0 || day.spendingCents > 0 || day.sideIncomeCents > 0
        let bg = LedgerTheme.heatColor(cents: day.spendingCents, maxCents: summary.maxDailySpendCents)

        return Button {
            store.selectedCalendarDate = day.date
        } label: {
            VStack(spacing: 2) {
                HStack(spacing: 2) {
                    Text("\(day.dayNumber)")
                        .font(.system(size: 13, weight: isSelected ? .bold : .semibold))
                        .foregroundStyle(hasActivity ? LedgerTheme.ink : LedgerTheme.muted.opacity(0.6))
                    if day.sideIncomeCents > 0 {
                        Circle()
                            .fill(LedgerTheme.moss)
                            .frame(width: 5, height: 5)
                    }
                }

                if day.spendingCents > 0 {
                    Text(LedgerFormat.yuan(day.spendingCents, compact: true))
                        .font(.system(size: 9.5, weight: .semibold))
                        .monospacedDigit()
                        .foregroundStyle(LedgerTheme.seal)
                        .lineLimit(1)
                        .minimumScaleFactor(0.7)
                } else {
                    Text(" ")
                        .font(.system(size: 9.5))
                }
            }
            .frame(maxWidth: .infinity)
            .frame(height: 52)
            .background(
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .fill(bg)
            )
            .overlay(
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .stroke(isSelected ? LedgerTheme.seal : Color.clear, lineWidth: isSelected ? 2 : 0)
            )
        }
        .buttonStyle(.plain)
        .accessibilityLabel("\(day.date) 净支出 \(LedgerFormat.yuan(day.spendingCents)) 元")
    }

    // MARK: - Selected Day Detail Card

    private var selectedDayCard: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .firstTextBaseline) {
                Text(LedgerFormat.shortDateTitle(store.selectedCalendarDate))
                    .font(.system(size: 16, weight: .semibold, design: .serif))
                    .foregroundStyle(LedgerTheme.ink)
                Spacer()
                if let agg = selectedDayAggregate {
                    HStack(spacing: 8) {
                        if agg.spendingCents > 0 {
                            Text("净支 ¥\(LedgerFormat.yuan(agg.spendingCents))")
                                .foregroundStyle(LedgerTheme.seal)
                        }
                        if agg.sideIncomeCents > 0 {
                            Text("外快 ¥\(LedgerFormat.yuan(agg.sideIncomeCents))")
                                .foregroundStyle(LedgerTheme.moss)
                        }
                    }
                    .font(.system(size: 12.5, weight: .semibold))
                    .monospacedDigit()
                }
            }
            .padding(.bottom, 8)

            Divider().overlay(LedgerTheme.divider)

            if selectedDayItems.isEmpty {
                Text("这一天没有收支明细")
                    .font(.system(size: 13.5))
                    .foregroundStyle(LedgerTheme.muted)
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 26)
            } else {
                ForEach(Array(selectedDayItems.enumerated()), id: \.element.id) { idx, tx in
                    Button {
                        selectedTx = tx
                    } label: {
                        TransactionRowView(tx: tx)
                    }
                    .buttonStyle(.plain)

                    if idx < selectedDayItems.count - 1 {
                        Divider().overlay(LedgerTheme.divider)
                    }
                }
            }
        }
        .ledgerCard(padding: 14)
    }
}
