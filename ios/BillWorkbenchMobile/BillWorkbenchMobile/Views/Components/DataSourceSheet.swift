import SwiftUI
import UniformTypeIdentifiers

/// Sheet for connecting/refreshing the iCloud Drive sync JSON or switching to Demo mode.
struct DataSourceSheet: View {
    @ObservedObject var store: LedgerStore
    @Environment(\.dismiss) private var dismiss
    @State private var showFileImporter = false

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    // Current source status card
                    VStack(alignment: .leading, spacing: 8) {
                        HStack {
                            Image(systemName: store.dataSource == .demo ? "sparkles" : "icloud.fill")
                                .foregroundStyle(store.dataSource == .demo ? LedgerTheme.brass : LedgerTheme.moss)
                            Text(currentSourceTitle)
                                .font(.system(size: 16, weight: .semibold))
                                .foregroundStyle(LedgerTheme.ink)
                        }

                        if let snap = store.snapshot {
                            Text("共 \(snap.transactionCount) 条记录 · 覆盖 \(snap.availableMonths.count) 个月份")
                                .font(.system(size: 13))
                                .foregroundStyle(LedgerTheme.muted)
                            Text("同步时间：\(LedgerFormat.isoToLocalDisplay(snap.exportedAt))")
                                .font(.system(size: 12))
                                .foregroundStyle(LedgerTheme.muted)
                        }

                        if store.hasPendingLocalWrites {
                            Text("有本机离线修改待写回 iCloud，联网后下拉刷新或点下方「立即同步」即可上传。")
                                .font(.system(size: 12.5))
                                .foregroundStyle(LedgerTheme.brass)
                                .padding(10)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .background(
                                    RoundedRectangle(cornerRadius: 10)
                                        .fill(LedgerTheme.brassSoft)
                                )
                        }

                        if let msg = store.lastSyncMessage {
                            Text(msg)
                                .font(.system(size: 12))
                                .foregroundStyle(LedgerTheme.moss)
                        }

                        if let err = store.lastError {
                            Text(err)
                                .font(.system(size: 12.5))
                                .foregroundStyle(LedgerTheme.seal)
                                .padding(10)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .background(
                                    RoundedRectangle(cornerRadius: 10)
                                        .fill(LedgerTheme.sealSoft)
                                )
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .ledgerCard()

                    // Actions card
                    VStack(spacing: 10) {
                        Button {
                            showFileImporter = true
                        } label: {
                            HStack {
                                Image(systemName: "icloud.and.arrow.down")
                                Text("从 iCloud Drive 选择同步文件")
                                    .font(.system(size: 15, weight: .semibold))
                            }
                            .foregroundStyle(Color(hex: 0xF8EFE4))
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 12)
                            .background(
                                RoundedRectangle(cornerRadius: 12, style: .continuous)
                                    .fill(LedgerTheme.seal)
                            )
                        }

                        if store.hasSavedICloudBookmark {
                            Button {
                                store.reloadFromSavedBookmark()
                            } label: {
                                HStack {
                                    Image(systemName: "arrow.clockwise")
                                    Text("立即刷新已绑定的 iCloud 文件")
                                        .font(.system(size: 14.5, weight: .medium))
                                }
                                .foregroundStyle(LedgerTheme.ink)
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 11)
                                .background(
                                    RoundedRectangle(cornerRadius: 12, style: .continuous)
                                        .fill(LedgerTheme.cardSubtle)
                                        .overlay(
                                            RoundedRectangle(cornerRadius: 12, style: .continuous)
                                                .stroke(LedgerTheme.line, lineWidth: 1)
                                        )
                                )
                            }
                        }

                        if store.dataSource != .demo {
                            Button {
                                store.loadBundledDemo()
                            } label: {
                                Text("切回内置虚构示例数据")
                                    .font(.system(size: 14))
                                    .foregroundStyle(LedgerTheme.muted)
                                    .frame(maxWidth: .infinity)
                                    .padding(.vertical, 8)
                            }
                        }
                    }
                    .ledgerCard()

                    // Soft-deleted records recovery card
                    if !store.deletedTransactions.isEmpty {
                        VStack(alignment: .leading, spacing: 8) {
                            Text("已删除记录（\(store.deletedTransactions.count) 条，可恢复）")
                                .font(.system(size: 15, weight: .semibold))
                                .foregroundStyle(LedgerTheme.ink)
                            ForEach(store.deletedTransactions) { tx in
                                HStack(spacing: 8) {
                                    VStack(alignment: .leading, spacing: 2) {
                                        Text(tx.displayMerchant)
                                            .font(.system(size: 13.5, weight: .medium))
                                            .foregroundStyle(LedgerTheme.ink)
                                            .lineLimit(1)
                                        Text("\(tx.date) · ¥\(LedgerFormat.yuan(tx.amountCents))")
                                            .font(.system(size: 11.5))
                                            .monospacedDigit()
                                            .foregroundStyle(LedgerTheme.muted)
                                    }
                                    Spacer()
                                    Button("恢复") {
                                        store.updateTransaction(id: tx.id, deleted: false)
                                    }
                                    .font(.system(size: 12.5, weight: .semibold))
                                    .foregroundStyle(LedgerTheme.moss)
                                    .padding(.horizontal, 10)
                                    .padding(.vertical, 5)
                                    .background(Capsule().fill(LedgerTheme.mossSoft))
                                    .buttonStyle(.plain)
                                }
                                .padding(.vertical, 4)
                            }
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .ledgerCard()
                    }

                    // Instructions card
                    VStack(alignment: .leading, spacing: 8) {
                        Text("同步步骤")
                            .font(.system(size: 15, weight: .semibold))
                            .foregroundStyle(LedgerTheme.ink)
                        stepRow("1", "Mac 端每次导入、改分类、审核、改备注后都会自动写入 iCloud Drive → 月末账单工作台 → bill-workbench-sync.json。")
                        stepRow("2", "首次在 iPhone 点上方按钮选中该文件；之后打开或下拉刷新即可自动双向合并。")
                        stepRow("3", "在 iPhone 上改分类、改备注、审核确认或删除，都会直接写回 iCloud（离线时先存本机，联网后自动上传）；冲突以最后修改时间为准。")
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .ledgerCard()
                }
                .padding(16)
            }
            .background(LedgerTheme.backgroundGradient.ignoresSafeArea())
            .navigationTitle("数据源与同步")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("关闭") { dismiss() }
                        .foregroundStyle(LedgerTheme.seal)
                }
            }
            .fileImporter(
                isPresented: $showFileImporter,
                allowedContentTypes: [.json],
                allowsMultipleSelection: false
            ) { result in
                switch result {
                case .success(let urls):
                    if let first = urls.first {
                        store.connectICloudFile(url: first)
                    }
                case .failure(let error):
                    store.lastError = "选择文件取消或失败：\(error.localizedDescription)"
                }
            }
        }
    }

    private var currentSourceTitle: String {
        switch store.dataSource {
        case .demo:
            return "当前使用：内置示例数据（虚构）"
        case .iCloudFile(let name):
            return "已连接 iCloud：\(name)"
        }
    }

    private func stepRow(_ num: String, _ text: String) -> some View {
        HStack(alignment: .top, spacing: 8) {
            Text(num)
                .font(.system(size: 11, weight: .bold))
                .foregroundStyle(Color(hex: 0xF8EFE4))
                .frame(width: 18, height: 18)
                .background(Circle().fill(LedgerTheme.seal))
            Text(text)
                .font(.system(size: 13))
                .foregroundStyle(LedgerTheme.muted)
                .fixedSize(horizontal: false, vertical: true)
        }
    }
}
