import SwiftUI

/// Single transaction row tailored for iPhone portrait screens.
struct TransactionRowView: View {
    let tx: BillTransaction
    var showDate: Bool = false

    private var amountColor: Color {
        if tx.direction == .out && !tx.countsAsSpending {
            return LedgerTheme.muted
        }
        if tx.folded {
            return LedgerTheme.muted
        }
        return tx.direction == .in ? LedgerTheme.moss : LedgerTheme.seal
    }

    private var amountPrefix: String {
        tx.direction == .in ? "+" : "-"
    }

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Circle()
                .fill(dotColor)
                .frame(width: 9, height: 9)
                .padding(.top, 6)

            VStack(alignment: .leading, spacing: 4) {
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    Text(tx.displayMerchant)
                        .font(.system(size: 15, weight: .semibold))
                        .foregroundStyle(tx.folded ? LedgerTheme.muted : LedgerTheme.ink)
                        .lineLimit(1)
                    Spacer(minLength: 4)
                }

                if !tx.description.isEmpty && tx.description != tx.merchant {
                    Text(tx.description)
                        .font(.system(size: 12.5))
                        .foregroundStyle(LedgerTheme.muted)
                        .lineLimit(1)
                }

                HStack(spacing: 5) {
                    Text(showDate ? "\(tx.date.suffix(5)) \(tx.time)" : tx.time)
                        .font(.system(size: 11.5))
                        .monospacedDigit()
                        .foregroundStyle(LedgerTheme.muted)

                    TagPill(text: tx.platformLabel, fg: LedgerTheme.muted, bg: LedgerTheme.paper)

                    TagPill(
                        text: tx.displayCategoryBadge,
                        fg: tx.isConfirmedCategory ? LedgerTheme.ink : LedgerTheme.muted,
                        bg: tx.isConfirmedCategory ? LedgerTheme.paperDeep : LedgerTheme.cardSubtle
                    )

                    if let statusTag = tx.statusTagText {
                        TagPill(text: statusTag, fg: LedgerTheme.seal, bg: LedgerTheme.sealSoft)
                    }

                    if tx.crossPlatform {
                        TagPill(text: "可能重复", fg: LedgerTheme.brass, bg: LedgerTheme.brassSoft)
                    }
                }
                .lineLimit(1)

                if !tx.userNote.isEmpty {
                    Text("备注：\(tx.userNote)")
                        .font(.system(size: 12))
                        .foregroundStyle(LedgerTheme.moss)
                        .lineLimit(2)
                }
            }

            VStack(alignment: .trailing, spacing: 2) {
                Text("\(amountPrefix)¥\(LedgerFormat.yuan(tx.amountCents))")
                    .font(.system(size: 15, weight: .semibold))
                    .monospacedDigit()
                    .foregroundStyle(amountColor)
                    .strikethrough(tx.folded && tx.direction == .out, color: LedgerTheme.muted)

                if tx.direction == .out && tx.refundOffsetCents > 0 && tx.netCents != tx.amountCents {
                    Text("净 ¥\(LedgerFormat.yuan(tx.netCents))")
                        .font(.system(size: 11, weight: .medium))
                        .monospacedDigit()
                        .foregroundStyle(LedgerTheme.muted)
                }
            }
            .fixedSize(horizontal: true, vertical: false)
        }
        .padding(.vertical, 10)
    }

    private var dotColor: Color {
        if tx.direction == .in {
            return LedgerTheme.moss
        }
        return LedgerTheme.categoryColor(tx.effectiveCategory ?? "未分类")
    }
}

struct TagPill: View {
    let text: String
    let fg: Color
    let bg: Color

    var body: some View {
        Text(text)
            .font(.system(size: 10.5, weight: .medium))
            .foregroundStyle(fg)
            .padding(.horizontal, 6)
            .padding(.vertical, 2)
            .background(Capsule().fill(bg))
    }
}

/// Interactive detail & edit sheet: edit category/income bucket, user note,
/// one-tap review confirmation, or soft-delete. Writes back to iCloud Drive automatically.
struct TransactionDetailSheet: View {
    let txId: String
    @ObservedObject var store: LedgerStore
    @Environment(\.dismiss) private var dismiss

    @State private var selectedMajor: String = ""
    @State private var selectedSub: String = ""
    @State private var customSub: String = ""
    @State private var selectedIncomeBucket: String = ""
    @State private var noteText: String = ""
    @State private var saveFeedback: String? = nil
    @State private var showDeleteConfirm: Bool = false
    @State private var didInitFields: Bool = false

    private var tx: BillTransaction? {
        store.transaction(byId: txId)
    }

    var body: some View {
        NavigationStack {
            Group {
                if let tx {
                    ScrollView {
                        VStack(spacing: 14) {
                            headerCard(tx)

                            if let suggested = tx.suggestedBadgeText {
                                quickReviewBanner(tx: tx, suggested: suggested)
                            }

                            if tx.direction != .neutral {
                                editCard(tx)
                            }

                            metadataCard(tx)
                            syncInfoCard(tx)

                            Button(role: .destructive) {
                                showDeleteConfirm = true
                            } label: {
                                Text("删除此条记录（软删除）")
                                    .font(.system(size: 13.5, weight: .medium))
                                    .foregroundStyle(LedgerTheme.seal)
                                    .frame(maxWidth: .infinity)
                                    .padding(.vertical, 10)
                                    .background(
                                        RoundedRectangle(cornerRadius: 12, style: .continuous)
                                            .fill(LedgerTheme.sealSoft.opacity(0.65))
                                    )
                            }
                            .padding(.bottom, 12)
                        }
                        .padding(16)
                    }
                    .onAppear {
                        if !didInitFields {
                            syncFormFrom(tx)
                            didInitFields = true
                        }
                    }
                } else {
                    Text("记录不存在或已删除")
                        .foregroundStyle(LedgerTheme.muted)
                }
            }
            .background(LedgerTheme.backgroundGradient.ignoresSafeArea())
            .navigationTitle("账单详情")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("完成") { dismiss() }
                        .foregroundStyle(LedgerTheme.seal)
                }
            }
            .confirmationDialog(
                "确认删除这条记录？",
                isPresented: $showDeleteConfirm,
                titleVisibility: .visible
            ) {
                Button("删除并同步", role: .destructive) {
                    store.updateTransaction(id: txId, deleted: true)
                    dismiss()
                }
                Button("取消", role: .cancel) {}
            } message: {
                Text("删除后会以软删除方式同步到 iCloud，Mac 端刷新后也会同步隐藏该记录。")
            }
        }
    }

    private func syncFormFrom(_ tx: BillTransaction) {
        noteText = tx.userNote
        if tx.direction == .out {
            let major = tx.confirmedCategory ?? tx.suggestedCategory ?? ""
            selectedMajor = LedgerTaxonomy.majors.contains(major) ? major : ""
            let sub = tx.confirmedSubcategory ?? tx.suggestedSubcategory ?? ""
            let presets = LedgerTaxonomy.subcategories(for: selectedMajor)
            if presets.contains(sub) {
                selectedSub = sub
                customSub = ""
            } else if !sub.isEmpty {
                selectedSub = "__custom__"
                customSub = sub
            } else {
                selectedSub = presets.first ?? "其他"
                customSub = ""
            }
        } else if tx.direction == .in {
            selectedIncomeBucket = tx.confirmedIncomeBucket ?? tx.suggestedIncomeBucket ?? "待定"
        }
    }

    // MARK: - Subviews

    private func headerCard(_ tx: BillTransaction) -> some View {
        VStack(spacing: 6) {
            Text(tx.displayMerchant)
                .font(.system(size: 18, weight: .semibold))
                .foregroundStyle(LedgerTheme.ink)
                .multilineTextAlignment(.center)

            Text("\(tx.direction == .in ? "+" : "-")¥\(LedgerFormat.yuan(tx.amountCents))")
                .font(.system(size: 32, weight: .bold, design: .rounded))
                .monospacedDigit()
                .foregroundStyle(tx.direction == .in ? LedgerTheme.moss : LedgerTheme.seal)

            if tx.direction == .out && tx.refundOffsetCents > 0 {
                Text("已确认退款抵消 ¥\(LedgerFormat.yuan(tx.refundOffsetCents))，净支出 ¥\(LedgerFormat.yuan(tx.netCents))")
                    .font(.system(size: 12.5))
                    .foregroundStyle(LedgerTheme.muted)
            }
        }
        .frame(maxWidth: .infinity)
        .ledgerCard()
    }

    private func quickReviewBanner(tx: BillTransaction, suggested: String) -> some View {
        HStack(spacing: 10) {
            VStack(alignment: .leading, spacing: 2) {
                Text("待审核确认")
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(LedgerTheme.moss)
                Text("建议归为「\(suggested)」")
                    .font(.system(size: 13.5, weight: .medium))
                    .foregroundStyle(LedgerTheme.ink)
            }
            Spacer()
            Button {
                if store.confirmSuggestedReview(id: tx.id), let updated = store.transaction(byId: tx.id) {
                    syncFormFrom(updated)
                    saveFeedback = store.lastSyncMessage ?? "已确认并保存"
                }
            } label: {
                Text("采用并确认")
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(Color(hex: 0xF8EFE4))
                    .padding(.horizontal, 12)
                    .padding(.vertical, 7)
                    .background(Capsule().fill(LedgerTheme.moss))
            }
            .buttonStyle(.plain)
        }
        .padding(12)
        .background(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .fill(LedgerTheme.mossSoft)
                .overlay(
                    RoundedRectangle(cornerRadius: 14, style: .continuous)
                        .stroke(LedgerTheme.moss.opacity(0.35), lineWidth: 1)
                )
        )
    }

    private func editCard(_ tx: BillTransaction) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(tx.direction == .out ? "编辑分类与备注" : "编辑收入分类与备注")
                .font(.system(size: 15, weight: .semibold, design: .serif))
                .foregroundStyle(LedgerTheme.ink)

            if tx.direction == .out {
                // Major category chips
                VStack(alignment: .leading, spacing: 6) {
                    Text("大类")
                        .font(.system(size: 12))
                        .foregroundStyle(LedgerTheme.muted)
                    HStack(spacing: 8) {
                        ForEach(LedgerTaxonomy.majors, id: \.self) { major in
                            choicePill(major, isOn: selectedMajor == major) {
                                selectedMajor = major
                                let presets = LedgerTaxonomy.subcategories(for: major)
                                if !presets.contains(selectedSub) {
                                    selectedSub = presets.first ?? "其他"
                                    customSub = ""
                                }
                            }
                        }
                    }
                }

                // Subcategory chips
                if !selectedMajor.isEmpty {
                    VStack(alignment: .leading, spacing: 6) {
                        Text("小类")
                            .font(.system(size: 12))
                            .foregroundStyle(LedgerTheme.muted)
                        ScrollView(.horizontal, showsIndicators: false) {
                            HStack(spacing: 6) {
                                ForEach(LedgerTaxonomy.subcategories(for: selectedMajor), id: \.self) { sub in
                                    choicePill(sub, isOn: selectedSub == sub, accent: LedgerTheme.seal) {
                                        selectedSub = sub
                                        customSub = ""
                                    }
                                }
                                choicePill("自定义", isOn: selectedSub == "__custom__", accent: LedgerTheme.brass) {
                                    selectedSub = "__custom__"
                                }
                            }
                        }

                        if selectedSub == "__custom__" {
                            TextField("输入自定义小类（最多30字）", text: $customSub)
                                .font(.system(size: 14))
                                .padding(.horizontal, 10)
                                .padding(.vertical, 8)
                                .background(
                                    RoundedRectangle(cornerRadius: 10)
                                        .fill(LedgerTheme.cardSubtle)
                                        .overlay(RoundedRectangle(cornerRadius: 10).stroke(LedgerTheme.line, lineWidth: 1))
                                )
                        }
                    }
                }
            } else if tx.direction == .in {
                VStack(alignment: .leading, spacing: 6) {
                    Text("收入分类（保存即确认）")
                        .font(.system(size: 12))
                        .foregroundStyle(LedgerTheme.muted)
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 6) {
                            ForEach(LedgerTaxonomy.incomeBuckets, id: \.self) { bucket in
                                choicePill(bucket, isOn: selectedIncomeBucket == bucket, accent: LedgerTheme.moss) {
                                    selectedIncomeBucket = bucket
                                }
                            }
                        }
                    }
                }
            }

            // User note field
            VStack(alignment: .leading, spacing: 6) {
                Text("我的备注")
                    .font(.system(size: 12))
                    .foregroundStyle(LedgerTheme.muted)
                TextField("添加备注（选填）", text: $noteText)
                    .font(.system(size: 14))
                    .foregroundStyle(LedgerTheme.ink)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 8)
                    .background(
                        RoundedRectangle(cornerRadius: 10, style: .continuous)
                            .fill(LedgerTheme.cardSubtle)
                            .overlay(
                                RoundedRectangle(cornerRadius: 10, style: .continuous)
                                    .stroke(LedgerTheme.line, lineWidth: 1)
                            )
                    )
            }

            Button {
                saveEdits(for: tx)
            } label: {
                Text("保存并同步")
                    .font(.system(size: 15, weight: .semibold))
                    .foregroundStyle(Color(hex: 0xF8EFE4))
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 11)
                    .background(
                        RoundedRectangle(cornerRadius: 12, style: .continuous)
                            .fill(LedgerTheme.seal)
                    )
            }
            .buttonStyle(.plain)

            if let feedback = saveFeedback {
                Text(feedback)
                    .font(.system(size: 12))
                    .foregroundStyle(store.hasPendingLocalWrites ? LedgerTheme.brass : LedgerTheme.moss)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .ledgerCard(padding: 14)
    }

    private func saveEdits(for tx: BillTransaction) {
        if tx.direction == .out {
            let finalSub = selectedSub == "__custom__" ? customSub : selectedSub
            store.updateTransaction(
                id: tx.id,
                expenseCategory: selectedMajor.isEmpty ? nil : selectedMajor,
                expenseSubcategory: selectedMajor.isEmpty ? nil : finalSub,
                userNote: noteText
            )
        } else if tx.direction == .in {
            store.updateTransaction(
                id: tx.id,
                incomeBucket: selectedIncomeBucket.isEmpty ? nil : selectedIncomeBucket,
                userNote: noteText
            )
        }
        saveFeedback = store.lastSyncMessage ?? "已保存"
    }

    private func choicePill(
        _ title: String,
        isOn: Bool,
        accent: Color = LedgerTheme.ink,
        action: @escaping () -> Void
    ) -> some View {
        Button(action: action) {
            Text(title)
                .font(.system(size: 12.5, weight: .medium))
                .foregroundStyle(isOn ? Color(hex: 0xF8EFE4) : LedgerTheme.ink)
                .padding(.horizontal, 11)
                .padding(.vertical, 6)
                .background(
                    Capsule()
                        .fill(isOn ? accent : LedgerTheme.cardSubtle)
                        .overlay(Capsule().stroke(isOn ? Color.clear : LedgerTheme.line, lineWidth: 1))
                )
        }
        .buttonStyle(.plain)
    }

    private func metadataCard(_ tx: BillTransaction) -> some View {
        VStack(spacing: 0) {
            detailRow("交易时间", tx.transactedAt)
            detailDivider
            detailRow("平台", tx.platformLabel)
            detailDivider
            detailRow("收支类型", tx.directionLabel)
            detailDivider
            detailRow("当前分类", tx.displayCategoryBadge + (tx.isConfirmedCategory ? "（已确认）" : "（未确认）"))
            if !tx.description.isEmpty {
                detailDivider
                detailRow("商品说明", tx.description)
            }
            if !tx.paymentMethod.isEmpty {
                detailDivider
                detailRow("支付方式", tx.paymentMethod)
            }
            if !tx.status.isEmpty {
                detailDivider
                detailRow("交易状态", tx.status)
            }
            if !tx.remark.isEmpty {
                detailDivider
                detailRow("原始备注", tx.remark)
            }
            if !tx.orderId.isEmpty {
                detailDivider
                detailRow("交易单号", tx.orderId, monospaced: true)
            }
        }
        .ledgerCard(padding: 14)
    }

    private func syncInfoCard(_ tx: BillTransaction) -> some View {
        VStack(spacing: 0) {
            detailRow("记录 ID", String(tx.id.prefix(16)) + "…", monospaced: true)
            detailDivider
            detailRow("最后更新", LedgerFormat.isoToLocalDisplay(tx.updatedAt), monospaced: true)
        }
        .ledgerCard(padding: 14)
    }

    private var detailDivider: some View {
        Divider().overlay(LedgerTheme.divider)
    }

    private func detailRow(
        _ label: String,
        _ value: String,
        valueColor: Color = LedgerTheme.ink,
        monospaced: Bool = false
    ) -> some View {
        HStack(alignment: .top, spacing: 12) {
            Text(label)
                .font(.system(size: 13))
                .foregroundStyle(LedgerTheme.muted)
                .frame(width: 72, alignment: .leading)
            Text(value)
                .font(.system(size: 13.5, design: monospaced ? .monospaced : .default))
                .foregroundStyle(valueColor)
                .frame(maxWidth: .infinity, alignment: .trailing)
                .multilineTextAlignment(.trailing)
                .textSelection(.enabled)
        }
        .padding(.vertical, 9)
    }
}
