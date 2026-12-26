import SwiftUI

/// Tab 2: 清单 — monthly transaction list with search, direction, category/bucket, and platform filters.
struct LedgerListView: View {
    @ObservedObject var store: LedgerStore
    @Binding var showDataSourceSheet: Bool

    @State private var direction: DirectionFilter = .all
    @State private var platform: PlatformFilter = .all
    @State private var selectedExpenseCategory: String? = nil
    @State private var selectedExpenseSubcategory: String? = nil
    @State private var selectedIncomeBucket: String? = nil
    @State private var searchText: String = ""
    @State private var selectedTx: BillTransaction? = nil

    private var filtered: [BillTransaction] {
        store.filteredTransactions(
            month: store.selectedMonth,
            direction: direction,
            platform: platform,
            expenseCategory: selectedExpenseCategory,
            expenseSubcategory: selectedExpenseSubcategory,
            incomeBucket: selectedIncomeBucket,
            searchText: searchText
        )
    }

    private var groupedByDate: [(date: String, items: [BillTransaction])] {
        var order: [String] = []
        var map: [String: [BillTransaction]] = [:]
        for tx in filtered {
            if map[tx.date] == nil {
                order.append(tx.date)
            }
            map[tx.date, default: []].append(tx)
        }
        return order.map { ($0, map[$0] ?? []) }
    }

    private var availableSubcategories: [String] {
        guard direction == .out, let cat = selectedExpenseCategory, cat != "未分类" else { return [] }
        let subs = Set(
            store.nonNeutralTransactions(in: store.selectedMonth)
                .filter { $0.direction == .out && ($0.effectiveCategory ?? "未分类") == cat }
                .compactMap { $0.effectiveSubcategory }
        )
        return subs.sorted()
    }

    private var availableIncomeBuckets: [String] {
        let buckets = Set(
            store.nonNeutralTransactions(in: store.selectedMonth)
                .filter { $0.direction == .in && !$0.isOffsetRefundIncome }
                .map { $0.effectiveIncomeBucket ?? "待定" }
        )
        return buckets.sorted()
    }

    private var subtotalOutCents: Int {
        filtered
            .filter { $0.direction == .out && $0.countsAsSpending }
            .reduce(0) { $0 + $1.netCents }
    }

    private var subtotalInCents: Int {
        filtered
            .filter { $0.direction == .in && !$0.isOffsetRefundIncome }
            .reduce(0) { $0 + $1.amountCents }
    }

    var body: some View {
        VStack(spacing: 0) {
            MonthBarView(title: "清单", store: store, showDataSourceSheet: $showDataSourceSheet)

            ScrollView {
                VStack(spacing: 12) {
                    filterPanel
                    subtotalStrip

                    if groupedByDate.isEmpty {
                        VStack(spacing: 6) {
                            Image(systemName: "doc.text.magnifyingglass")
                                .font(.system(size: 26))
                                .foregroundStyle(LedgerTheme.muted.opacity(0.6))
                            Text("当前筛选条件下没有账单")
                                .font(.system(size: 14))
                                .foregroundStyle(LedgerTheme.muted)
                        }
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 44)
                        .ledgerCard()
                    } else {
                        ForEach(groupedByDate, id: \.date) { group in
                            dateGroupCard(date: group.date, items: group.items)
                        }
                    }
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
        .sheet(item: $selectedTx) { tx in
            TransactionDetailSheet(txId: tx.id, store: store)
                .presentationDetents([.medium, .large])
        }
    }

    // MARK: - Filter Panel

    private var filterPanel: some View {
        VStack(spacing: 10) {
            // Search input
            HStack(spacing: 8) {
                Image(systemName: "magnifyingglass")
                    .font(.system(size: 13))
                    .foregroundStyle(LedgerTheme.muted)
                TextField("搜商户、商品说明、备注…", text: $searchText)
                    .font(.system(size: 14))
                    .foregroundStyle(LedgerTheme.ink)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                if !searchText.isEmpty {
                    Button {
                        searchText = ""
                    } label: {
                        Image(systemName: "xmark.circle.fill")
                            .font(.system(size: 14))
                            .foregroundStyle(LedgerTheme.muted)
                    }
                }
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
            .background(
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .fill(LedgerTheme.cardSubtle)
                    .overlay(
                        RoundedRectangle(cornerRadius: 10, style: .continuous)
                            .stroke(LedgerTheme.line, lineWidth: 1)
                    )
            )

            // Direction + Platform row
            HStack(spacing: 8) {
                HStack(spacing: 0) {
                    ForEach(DirectionFilter.allCases) { item in
                        Button {
                            direction = item
                            if item != .out {
                                selectedExpenseCategory = nil
                                selectedExpenseSubcategory = nil
                            }
                            if item != .in {
                                selectedIncomeBucket = nil
                            }
                        } label: {
                            Text(item.rawValue)
                                .font(.system(size: 12.5, weight: .medium))
                                .foregroundStyle(direction == item ? Color(hex: 0xF8EFE4) : LedgerTheme.ink)
                                .padding(.horizontal, 12)
                                .padding(.vertical, 6)
                                .background(direction == item ? LedgerTheme.ink : Color.clear)
                        }
                        .buttonStyle(.plain)
                    }
                }
                .background(LedgerTheme.cardSubtle)
                .clipShape(Capsule())
                .overlay(Capsule().stroke(LedgerTheme.line, lineWidth: 1))

                Spacer()

                Menu {
                    ForEach(PlatformFilter.allCases) { p in
                        Button {
                            platform = p
                        } label: {
                            if platform == p {
                                Label(p.rawValue, systemImage: "checkmark")
                            } else {
                                Text(p.rawValue)
                            }
                        }
                    }
                } label: {
                    HStack(spacing: 4) {
                        Text(platform.rawValue)
                            .font(.system(size: 12.5, weight: .medium))
                        Image(systemName: "chevron.down")
                            .font(.system(size: 10, weight: .semibold))
                    }
                    .foregroundStyle(platform == .all ? LedgerTheme.muted : LedgerTheme.seal)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 6)
                    .background(
                        Capsule()
                            .fill(LedgerTheme.cardSubtle)
                            .overlay(Capsule().stroke(LedgerTheme.line, lineWidth: 1))
                    )
                }
            }

            // Contextual category chips
            if direction == .out {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        filterChip("全部支出", isOn: selectedExpenseCategory == nil) {
                            selectedExpenseCategory = nil
                            selectedExpenseSubcategory = nil
                        }
                        ForEach(LedgerTheme.majorOrder, id: \.self) { cat in
                            filterChip(cat, isOn: selectedExpenseCategory == cat) {
                                if selectedExpenseCategory == cat {
                                    selectedExpenseCategory = nil
                                    selectedExpenseSubcategory = nil
                                } else {
                                    selectedExpenseCategory = cat
                                    selectedExpenseSubcategory = nil
                                }
                            }
                        }
                    }
                }

                if !availableSubcategories.isEmpty {
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 6) {
                            filterChip("全部小类", isOn: selectedExpenseSubcategory == nil, subtle: true) {
                                selectedExpenseSubcategory = nil
                            }
                            ForEach(availableSubcategories, id: \.self) { sub in
                                filterChip(sub, isOn: selectedExpenseSubcategory == sub, subtle: true) {
                                    selectedExpenseSubcategory = (selectedExpenseSubcategory == sub) ? nil : sub
                                }
                            }
                        }
                    }
                }
            } else if direction == .in && !availableIncomeBuckets.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        filterChip("全部收入", isOn: selectedIncomeBucket == nil) {
                            selectedIncomeBucket = nil
                        }
                        ForEach(availableIncomeBuckets, id: \.self) { bucket in
                            filterChip(bucket, isOn: selectedIncomeBucket == bucket) {
                                selectedIncomeBucket = (selectedIncomeBucket == bucket) ? nil : bucket
                            }
                        }
                    }
                }
            }
        }
        .ledgerCard(padding: 12)
    }

    private func filterChip(_ title: String, isOn: Bool, subtle: Bool = false, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title)
                .font(.system(size: subtle ? 11.5 : 12, weight: .medium))
                .foregroundStyle(isOn ? Color(hex: 0xF8EFE4) : LedgerTheme.ink)
                .padding(.horizontal, 10)
                .padding(.vertical, 5)
                .background(
                    Capsule()
                        .fill(isOn ? (subtle ? LedgerTheme.seal : LedgerTheme.ink) : LedgerTheme.cardSubtle)
                        .overlay(
                            Capsule()
                                .stroke(isOn ? Color.clear : LedgerTheme.line, lineWidth: 1)
                        )
                )
        }
        .buttonStyle(.plain)
    }

    // MARK: - Subtotal Strip

    private var subtotalStrip: some View {
        HStack {
            Text("共 \(filtered.count) 笔")
                .font(.system(size: 12.5, weight: .medium))
                .foregroundStyle(LedgerTheme.muted)
            Spacer()
            if direction != .in {
                Text("净支 ¥\(LedgerFormat.yuan(subtotalOutCents))")
                    .font(.system(size: 12.5, weight: .semibold))
                    .monospacedDigit()
                    .foregroundStyle(LedgerTheme.seal)
            }
            if direction == .all {
                Text("·")
                    .foregroundStyle(LedgerTheme.muted)
            }
            if direction != .out {
                Text("收入 ¥\(LedgerFormat.yuan(subtotalInCents))")
                    .font(.system(size: 12.5, weight: .semibold))
                    .monospacedDigit()
                    .foregroundStyle(LedgerTheme.moss)
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 9)
        .background(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .fill(LedgerTheme.cardSubtle)
                .overlay(
                    RoundedRectangle(cornerRadius: 12, style: .continuous)
                        .stroke(LedgerTheme.line, lineWidth: 1)
                )
        )
    }

    // MARK: - Date Group Card

    private func dateGroupCard(date: String, items: [BillTransaction]) -> some View {
        let dayNetSpend = items
            .filter { $0.direction == .out && $0.countsAsSpending }
            .reduce(0) { $0 + $1.netCents }

        return VStack(alignment: .leading, spacing: 0) {
            HStack {
                Text(LedgerFormat.shortDateTitle(date))
                    .font(.system(size: 13.5, weight: .semibold))
                    .foregroundStyle(LedgerTheme.ink)
                Spacer()
                if dayNetSpend > 0 {
                    Text("支 ¥\(LedgerFormat.yuan(dayNetSpend))")
                        .font(.system(size: 12, weight: .medium))
                        .monospacedDigit()
                        .foregroundStyle(LedgerTheme.muted)
                }
            }
            .padding(.bottom, 6)

            Divider().overlay(LedgerTheme.divider)

            ForEach(Array(items.enumerated()), id: \.element.id) { idx, tx in
                Button {
                    selectedTx = tx
                } label: {
                    TransactionRowView(tx: tx)
                }
                .buttonStyle(.plain)

                if idx < items.count - 1 {
                    Divider().overlay(LedgerTheme.divider)
                }
            }
        }
        .ledgerCard(padding: 14)
    }
}
