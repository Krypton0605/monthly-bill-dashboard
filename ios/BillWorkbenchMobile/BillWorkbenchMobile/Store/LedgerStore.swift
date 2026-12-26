import Combine
import Foundation

/// Central ledger state for the iPhone companion app with offline-capable editing
/// and Last-Write-Wins bidirectional iCloud Drive sync.
final class LedgerStore: ObservableObject {
    private static let bookmarkKey = "bill_workbench_icloud_bookmark_v1"
    private static let sourceModeKey = "bill_workbench_source_mode_v1"
    private static let localCacheFilename = "local_icloud_cache_v1.json"

    @Published var snapshot: SyncSnapshot?
    @Published var selectedMonth: String = ""
    @Published var selectedCalendarDate: String = ""
    @Published var dataSource: DataSourceMode = .demo
    @Published var lastError: String?
    @Published var lastSyncMessage: String?
    @Published var hasPendingLocalWrites: Bool = false
    @Published var isLoading: Bool = false

    init(autoLoad: Bool = true) {
        if autoLoad {
            loadInitial()
        }
    }

    var availableMonths: [String] {
        snapshot?.availableMonths.sorted() ?? []
    }

    var activeTransactions: [BillTransaction] {
        (snapshot?.transactions ?? []).filter { !$0.deleted }
    }

    var deletedTransactions: [BillTransaction] {
        (snapshot?.transactions ?? []).filter { $0.deleted }
    }

    var hasSavedICloudBookmark: Bool {
        UserDefaults.standard.data(forKey: Self.bookmarkKey) != nil
    }

    func transaction(byId id: String) -> BillTransaction? {
        snapshot?.transactions.first { $0.id == id }
    }

    // MARK: - Loading & Bidirectional Sync

    func loadInitial() {
        let preferred = UserDefaults.standard.string(forKey: Self.sourceModeKey)
        if preferred == "icloud", hasSavedICloudBookmark {
            // Load offline local cache first so UI renders instantly even without network
            if let cached = loadLocalCache() {
                applySnapshot(cached, mode: .iCloudFile(name: "bill-workbench-sync.json"))
            }
            reloadFromSavedBookmark()
        } else {
            loadBundledDemo()
        }
    }

    func loadBundledDemo() {
        isLoading = true
        lastError = nil
        lastSyncMessage = nil
        defer { isLoading = false }

        guard let url = Bundle.main.url(forResource: "demo_sync_snapshot", withExtension: "json") else {
            lastError = "未找到内置示例数据文件。"
            return
        }
        do {
            let data = try Data(contentsOf: url)
            try applySnapshotData(data, mode: .demo)
            UserDefaults.standard.set("demo", forKey: Self.sourceModeKey)
        } catch {
            lastError = "读取示例数据失败：\(error.localizedDescription)"
        }
    }

    /// Connect a user-picked iCloud Drive JSON file and save its security-scoped bookmark.
    func connectICloudFile(url: URL) {
        isLoading = true
        lastError = nil
        defer { isLoading = false }

        let granted = url.startAccessingSecurityScopedResource()
        defer {
            if granted { url.stopAccessingSecurityScopedResource() }
        }

        do {
            try? FileManager.default.startDownloadingUbiquitousItem(at: url)
            let data = try readCoordinatedData(from: url)
            let remote = try decodeSnapshot(data)

            let finalSnapshot: SyncSnapshot
            if dataSource != .demo, let local = snapshot ?? loadLocalCache() {
                finalSnapshot = Self.mergeSnapshots(local: local, remote: remote)
            } else {
                finalSnapshot = remote
            }

            applySnapshot(finalSnapshot, mode: .iCloudFile(name: url.lastPathComponent))
            saveLocalCache(finalSnapshot)

            if hasPendingLocalWrites {
                try writeCoordinatedSnapshot(finalSnapshot, to: url)
                hasPendingLocalWrites = false
                lastSyncMessage = "已合并并写回 iCloud"
            }

            if let bookmark = try? url.bookmarkData(
                options: [],
                includingResourceValuesForKeys: nil,
                relativeTo: nil
            ) {
                UserDefaults.standard.set(bookmark, forKey: Self.bookmarkKey)
                UserDefaults.standard.set("icloud", forKey: Self.sourceModeKey)
            }
        } catch {
            lastError = "无法读取所选文件：\(error.localizedDescription)"
        }
    }

    /// Pull & merge from the saved iCloud Drive bookmark; if local has newer edits, write merged back.
    func reloadFromSavedBookmark() {
        guard let bookmark = UserDefaults.standard.data(forKey: Self.bookmarkKey) else {
            lastError = "尚未选择 iCloud Drive 同步文件，请先在数据源中选择。"
            return
        }
        isLoading = true
        lastError = nil
        defer { isLoading = false }

        do {
            var isStale = false
            let url = try URL(
                resolvingBookmarkData: bookmark,
                options: [],
                relativeTo: nil,
                bookmarkDataIsStale: &isStale
            )
            let granted = url.startAccessingSecurityScopedResource()
            defer {
                if granted { url.stopAccessingSecurityScopedResource() }
            }

            try? FileManager.default.startDownloadingUbiquitousItem(at: url)
            let data = try readCoordinatedData(from: url)
            let remote = try decodeSnapshot(data)

            let localBase = (dataSource != .demo ? snapshot : nil) ?? loadLocalCache()
            let merged: SyncSnapshot
            let localHadNewer: Bool
            if let localBase {
                merged = Self.mergeSnapshots(local: localBase, remote: remote)
                localHadNewer = (merged.transactions != remote.transactions)
            } else {
                merged = remote
                localHadNewer = false
            }

            applySnapshot(merged, mode: .iCloudFile(name: url.lastPathComponent))
            saveLocalCache(merged)

            if localHadNewer || hasPendingLocalWrites {
                var toWrite = merged
                toWrite.exportedAt = Self.utcNowISO()
                toWrite.source = "ios-workbench"
                try writeCoordinatedSnapshot(toWrite, to: url)
                applySnapshot(toWrite, mode: .iCloudFile(name: url.lastPathComponent))
                saveLocalCache(toWrite)
                hasPendingLocalWrites = false
                lastSyncMessage = "已双向合并并写回 iCloud"
            }

            if isStale, let refreshed = try? url.bookmarkData(
                options: [],
                includingResourceValuesForKeys: nil,
                relativeTo: nil
            ) {
                UserDefaults.standard.set(refreshed, forKey: Self.bookmarkKey)
            }
        } catch {
            lastError = "刷新 iCloud 文件失败（离线时仍可继续编辑，联网后自动同步）：\(error.localizedDescription)"
            if snapshot == nil {
                if let cached = loadLocalCache() {
                    applySnapshot(cached, mode: .iCloudFile(name: "bill-workbench-sync.json"))
                } else {
                    loadBundledDemo()
                }
            }
        }
    }

    func refreshCurrentSource() {
        switch dataSource {
        case .demo:
            loadBundledDemo()
        case .iCloudFile:
            reloadFromSavedBookmark()
        }
    }

    func clearSavedBookmarkAndUseDemo() {
        UserDefaults.standard.removeObject(forKey: Self.bookmarkKey)
        UserDefaults.standard.set("demo", forKey: Self.sourceModeKey)
        hasPendingLocalWrites = false
        loadBundledDemo()
    }

    // MARK: - Editing Operations (updates `updatedAt`, persists locally + writes back to iCloud)

    @discardableResult
    func updateTransaction(
        id: String,
        expenseCategory: String? = nil,
        expenseSubcategory: String? = nil,
        incomeBucket: String? = nil,
        userNote: String? = nil,
        deleted: Bool? = nil
    ) -> Bool {
        guard var snap = snapshot,
              let idx = snap.transactions.firstIndex(where: { $0.id == id }) else {
            return false
        }

        let now = Self.utcNowISO()
        var tx = snap.transactions[idx]

        if tx.direction == .out, let cat = expenseCategory {
            if LedgerTaxonomy.majors.contains(cat) {
                let cleanedSub = (expenseSubcategory ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                let finalSub = cleanedSub.isEmpty ? (LedgerTaxonomy.subcategories(for: cat).first ?? "其他") : String(cleanedSub.prefix(30))
                if tx.confirmedCategory != cat || tx.confirmedSubcategory != finalSub {
                    tx.confirmedCategory = cat
                    tx.confirmedSubcategory = finalSub
                    tx.suggestedCategory = cat
                    tx.suggestedSubcategory = finalSub
                    tx.effectiveCategory = cat
                    tx.effectiveSubcategory = finalSub
                    tx.categoryUpdatedAt = now
                }
            }
        }

        if tx.direction == .in, let bucket = incomeBucket {
            if LedgerTaxonomy.incomeBuckets.contains(bucket) {
                if tx.confirmedIncomeBucket != bucket {
                    tx.confirmedIncomeBucket = bucket
                    tx.suggestedIncomeBucket = bucket
                    tx.effectiveIncomeBucket = bucket
                    tx.categoryUpdatedAt = now
                }
            }
        }

        if let note = userNote {
            let cleanedNote = String(note.trimmingCharacters(in: .whitespacesAndNewlines).prefix(500))
            if tx.userNote != cleanedNote {
                tx.userNote = cleanedNote
                tx.noteUpdatedAt = now
            }
        }

        if let isDeleted = deleted, tx.deleted != isDeleted {
            tx.deleted = isDeleted
            let delTs = isDeleted ? now : Self.nextLaterISO(tx.deletedUpdatedAt, tx.updatedAt)
            tx.deletedUpdatedAt = delTs
            if Self.isLater(delTs, than: now) {
                tx.updatedAt = delTs
            } else {
                tx.updatedAt = now
            }
        } else {
            tx.updatedAt = now
        }
        snap.transactions[idx] = tx
        snap.exportedAt = now
        snap.source = "ios-workbench"
        snap = Self.recomputeEnvelope(snap)

        applySnapshot(snap, mode: dataSource)
        persistEditToICloud(snap)
        return true
    }

    /// One-tap review confirmation using the existing suggestion.
    @discardableResult
    func confirmSuggestedReview(id: String) -> Bool {
        guard let tx = transaction(byId: id) else { return false }
        switch tx.direction {
        case .out:
            guard let cat = tx.suggestedCategory, LedgerTaxonomy.majors.contains(cat) else { return false }
            let sub = tx.suggestedSubcategory ?? LedgerTaxonomy.subcategories(for: cat).first ?? "其他"
            return updateTransaction(id: id, expenseCategory: cat, expenseSubcategory: sub)
        case .in:
            guard let bucket = tx.suggestedIncomeBucket, LedgerTaxonomy.incomeBuckets.contains(bucket) else { return false }
            return updateTransaction(id: id, incomeBucket: bucket)
        case .neutral:
            return false
        }
    }

    private func persistEditToICloud(_ updated: SyncSnapshot) {
        guard case .iCloudFile = dataSource else {
            lastSyncMessage = "示例模式：已本地更新（不写入 iCloud）"
            return
        }

        // Always persist to local cache first so offline edits survive app restarts
        saveLocalCache(updated)

        guard let bookmark = UserDefaults.standard.data(forKey: Self.bookmarkKey) else {
            hasPendingLocalWrites = true
            lastSyncMessage = "已离线保存，重新绑定 iCloud 文件后自动写回"
            return
        }

        do {
            var isStale = false
            let url = try URL(
                resolvingBookmarkData: bookmark,
                options: [],
                relativeTo: nil,
                bookmarkDataIsStale: &isStale
            )
            let granted = url.startAccessingSecurityScopedResource()
            defer {
                if granted { url.stopAccessingSecurityScopedResource() }
            }

            // Merge with whatever is currently in the iCloud Drive file before writing
            var toWrite = updated
            if let existingData = try? readCoordinatedData(from: url),
               let remote = try? decodeSnapshot(existingData) {
                toWrite = Self.mergeSnapshots(local: updated, remote: remote)
                toWrite.exportedAt = Self.utcNowISO()
                toWrite.source = "ios-workbench"
            }

            // Coordinated write succeeds even offline (iOS writes to local ubiquitous container and uploads when online)
            try writeCoordinatedSnapshot(toWrite, to: url)
            applySnapshot(toWrite, mode: dataSource)
            saveLocalCache(toWrite)
            hasPendingLocalWrites = false
            lastError = nil
            lastSyncMessage = "已保存并写入 iCloud（离线会在联网后自动上传）"
        } catch {
            hasPendingLocalWrites = true
            lastError = "已离线保存在本机，写回 iCloud 稍后重试：\(error.localizedDescription)"
            lastSyncMessage = "已保存在本机，待同步到 iCloud"
        }
    }

    // MARK: - Merge & Snapshot Helpers (Per-Field Last-Write-Wins)

    static func mergeSnapshots(local: SyncSnapshot, remote: SyncSnapshot) -> SyncSnapshot {
        var byId: [String: BillTransaction] = [:]
        var orderedIds: [String] = []

        for tx in remote.transactions {
            byId[tx.id] = tx
            orderedIds.append(tx.id)
        }

        for localTx in local.transactions {
            if let remoteTx = byId[localTx.id] {
                byId[localTx.id] = mergeTransaction(local: localTx, remote: remoteTx)
            } else {
                byId[localTx.id] = localTx
                orderedIds.append(localTx.id)
            }
        }

        let mergedTxs = orderedIds.compactMap { byId[$0] }
            .sorted { lhs, rhs in
                if lhs.transactedAt != rhs.transactedAt {
                    return lhs.transactedAt > rhs.transactedAt
                }
                return lhs.localId > rhs.localId
            }

        let base = SyncSnapshot(
            schemaVersion: max(local.schemaVersion, remote.schemaVersion),
            appIdentifier: remote.appIdentifier.isEmpty ? local.appIdentifier : remote.appIdentifier,
            exportedAt: isLater(local.exportedAt, than: remote.exportedAt) ? local.exportedAt : remote.exportedAt,
            source: remote.source,
            availableMonths: [],
            transactionCount: 0,
            transactions: mergedTxs
        )
        return recomputeEnvelope(base)
    }

    /// Merge two versions of the same transaction independently per field group:
    /// category, user_note, refund, and deleted — so editing one field never clobbers another.
    /// Legacy records lacking per-field timestamps never overwrite locally confirmed categories or refunds.
    static func mergeTransaction(local: BillTransaction, remote: BillTransaction) -> BillTransaction {
        var merged = remote

        // 1. Category / income bucket
        let hasLocalCatTs = local.categoryUpdatedAt != nil
        let hasRemoteCatTs = remote.categoryUpdatedAt != nil
        if hasLocalCatTs && hasRemoteCatTs {
            if isLater(local.categoryUpdatedAt ?? "", than: remote.categoryUpdatedAt ?? "") {
                applyCategory(from: local, to: &merged)
            }
        } else if hasLocalCatTs && !hasRemoteCatTs {
            // Local has explicit per-field timestamp; keep local unless remote has a newer confirmed value & local is unconfirmed
            if !(local.confirmedCategory == nil && local.confirmedIncomeBucket == nil &&
                 (remote.confirmedCategory != nil || remote.confirmedIncomeBucket != nil) &&
                 isLater(remote.updatedAt, than: local.updatedAt)) {
                applyCategory(from: local, to: &merged)
            }
        } else if !hasLocalCatTs && hasRemoteCatTs {
            // Remote has explicit per-field timestamp; keep remote unless remote is empty and local is confirmed
            if remote.confirmedCategory == nil && remote.confirmedIncomeBucket == nil &&
                (local.confirmedCategory != nil || local.confirmedIncomeBucket != nil) &&
                isLater(local.updatedAt, than: remote.updatedAt) {
                applyCategory(from: local, to: &merged)
            }
        } else {
            // Both legacy: never overwrite a confirmed category with nil
            let localConfirmed = local.confirmedCategory != nil || local.confirmedIncomeBucket != nil
            let remoteConfirmed = remote.confirmedCategory != nil || remote.confirmedIncomeBucket != nil
            if (localConfirmed && !remoteConfirmed) || (localConfirmed == remoteConfirmed && isLater(local.updatedAt, than: remote.updatedAt)) {
                applyCategory(from: local, to: &merged)
            }
        }

        // 2. User note
        let localNoteTs = local.noteUpdatedAt ?? local.updatedAt
        let remoteNoteTs = remote.noteUpdatedAt ?? remote.updatedAt
        if local.noteUpdatedAt != nil {
            if isLater(localNoteTs, than: remoteNoteTs) {
                merged.userNote = local.userNote
                merged.noteUpdatedAt = local.noteUpdatedAt
            }
        } else if !local.userNote.isEmpty && isLater(local.updatedAt, than: remoteNoteTs) {
            merged.userNote = local.userNote
            merged.noteUpdatedAt = local.updatedAt
        }

        // 3. Refund status & offset
        let hasLocalRefundTs = local.refundUpdatedAt != nil
        let hasRemoteRefundTs = remote.refundUpdatedAt != nil
        if hasLocalRefundTs && hasRemoteRefundTs {
            if isLater(local.refundUpdatedAt ?? "", than: remote.refundUpdatedAt ?? "") {
                applyRefund(from: local, to: &merged)
            }
        } else if hasLocalRefundTs && !hasRemoteRefundTs {
            applyRefund(from: local, to: &merged)
        } else if !hasLocalRefundTs && !hasRemoteRefundTs {
            let localRefunded = local.refundStatus == "confirmed" || local.refundStatus == "partial" || local.refundOffsetCents > 0
            let remoteRefunded = remote.refundStatus == "confirmed" || remote.refundStatus == "partial" || remote.refundOffsetCents > 0
            if (localRefunded && !remoteRefunded) || (localRefunded == remoteRefunded && isLater(local.updatedAt, than: remote.updatedAt)) {
                applyRefund(from: local, to: &merged)
            }
        }

        // 4. Soft-delete
        let localDelTs = local.deletedUpdatedAt ?? local.updatedAt
        let remoteDelTs = remote.deletedUpdatedAt ?? remote.updatedAt
        if local.deletedUpdatedAt != nil || (local.deleted && !remote.deleted) {
            if isLater(localDelTs, than: remoteDelTs) {
                merged.deleted = local.deleted
                merged.deletedUpdatedAt = local.deletedUpdatedAt ?? local.updatedAt
            }
        }

        let candidates = [
            remote.updatedAt,
            local.updatedAt,
            merged.categoryUpdatedAt ?? "",
            merged.noteUpdatedAt ?? "",
            merged.refundUpdatedAt ?? "",
            merged.deletedUpdatedAt ?? "",
        ].filter { !$0.isEmpty }
        if let latest = candidates.max(by: { isLater($1, than: $0) }) {
            merged.updatedAt = latest
        }

        return merged
    }

    private static func applyCategory(from src: BillTransaction, to dst: inout BillTransaction) {
        dst.confirmedCategory = src.confirmedCategory
        dst.confirmedSubcategory = src.confirmedSubcategory
        dst.suggestedCategory = src.suggestedCategory
        dst.suggestedSubcategory = src.suggestedSubcategory
        dst.effectiveCategory = src.effectiveCategory
        dst.effectiveSubcategory = src.effectiveSubcategory
        dst.confirmedIncomeBucket = src.confirmedIncomeBucket
        dst.suggestedIncomeBucket = src.suggestedIncomeBucket
        dst.effectiveIncomeBucket = src.effectiveIncomeBucket
        dst.categoryUpdatedAt = src.categoryUpdatedAt
    }

    private static func applyRefund(from src: BillTransaction, to dst: inout BillTransaction) {
        dst.refundStatus = src.refundStatus
        dst.refundOffsetCents = src.refundOffsetCents
        dst.netCents = src.netCents
        dst.folded = src.folded
        dst.isOffsetRefundIncome = src.isOffsetRefundIncome
        dst.refundUpdatedAt = src.refundUpdatedAt
    }

    static func nextLaterISO(_ timestamps: String?...) -> String {
        let now = Date()
        var maxDate = now
        var bumped = false
        for ts in timestamps {
            if let ts, let d = parseISO(ts), d >= maxDate {
                maxDate = d
                bumped = true
            }
        }
        let target = bumped ? maxDate.addingTimeInterval(0.001) : now
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        formatter.timeZone = TimeZone(secondsFromGMT: 0)
        return formatter.string(from: target)
    }

    static func recomputeEnvelope(_ snap: SyncSnapshot) -> SyncSnapshot {
        var copy = snap
        let active = snap.transactions.filter { !$0.deleted }
        copy.transactionCount = active.count
        copy.availableMonths = Array(Set(active.map { $0.month }.filter { $0.count == 7 })).sorted()
        return copy
    }

    static func parseISO(_ value: String) -> Date? {
        let withFrac = ISO8601DateFormatter()
        withFrac.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let d = withFrac.date(from: value) { return d }

        let plain = ISO8601DateFormatter()
        plain.formatOptions = [.withInternetDateTime]
        return plain.date(from: value)
    }

    static func isLater(_ lhs: String, than rhs: String) -> Bool {
        guard let d1 = parseISO(lhs) else { return false }
        guard let d2 = parseISO(rhs) else { return true }
        return d1 > d2
    }

    static func utcNowISO() -> String {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        formatter.timeZone = TimeZone(secondsFromGMT: 0)
        return formatter.string(from: Date())
    }

    func applySnapshotData(_ data: Data, mode: DataSourceMode) throws {
        let decoded = try decodeSnapshot(data)
        applySnapshot(decoded, mode: mode)
    }

    private func decodeSnapshot(_ data: Data) throws -> SyncSnapshot {
        let decoded = try JSONDecoder().decode(SyncSnapshot.self, from: data)
        guard decoded.schemaVersion >= 1 else {
            throw NSError(
                domain: "BillWorkbench",
                code: 1,
                userInfo: [NSLocalizedDescriptionKey: "不支持的同步文件版本。"]
            )
        }
        return Self.recomputeEnvelope(decoded)
    }

    private func applySnapshot(_ snap: SyncSnapshot, mode: DataSourceMode) {
        self.snapshot = snap
        self.dataSource = mode

        let months = snap.availableMonths.sorted()
        if selectedMonth.isEmpty || !months.contains(selectedMonth) {
            selectedMonth = months.last ?? currentMonthString()
        }
        syncDefaultCalendarDate()
    }

    private func localCacheURL() -> URL? {
        FileManager.default.urls(for: .documentDirectory, in: .userDomainMask).first?
            .appendingPathComponent(Self.localCacheFilename)
    }

    private func saveLocalCache(_ snap: SyncSnapshot) {
        guard let url = localCacheURL() else { return }
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        if let data = try? encoder.encode(snap) {
            try? data.write(to: url, options: .atomic)
        }
    }

    private func loadLocalCache() -> SyncSnapshot? {
        guard let url = localCacheURL(),
              let data = try? Data(contentsOf: url) else { return nil }
        return try? decodeSnapshot(data)
    }

    private func readCoordinatedData(from url: URL) throws -> Data {
        var coordinationError: NSError?
        var readResult: Result<Data, Error>?
        let coordinator = NSFileCoordinator(filePresenter: nil)
        coordinator.coordinate(readingItemAt: url, options: [], error: &coordinationError) { coordinatedURL in
            readResult = Result { try Data(contentsOf: coordinatedURL) }
        }
        if let coordinationError { throw coordinationError }
        switch readResult {
        case .success(let data): return data
        case .failure(let err): throw err
        case .none: return try Data(contentsOf: url)
        }
    }

    private func writeCoordinatedSnapshot(_ snap: SyncSnapshot, to url: URL) throws {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted]
        let payload = try encoder.encode(snap)

        var coordinationError: NSError?
        var writeResult: Result<Void, Error>?
        let coordinator = NSFileCoordinator(filePresenter: nil)
        coordinator.coordinate(writingItemAt: url, options: .forReplacing, error: &coordinationError) { coordinatedURL in
            writeResult = Result {
                try payload.write(to: coordinatedURL, options: .atomic)
            }
        }
        if let coordinationError { throw coordinationError }
        if case .failure(let err) = writeResult {
            throw err
        }
    }

    // MARK: - Month Navigation

    func stepMonth(by delta: Int) {
        let parts = selectedMonth.split(separator: "-")
        guard parts.count == 2, let year = Int(parts[0]), let month = Int(parts[1]) else { return }
        var total = year * 12 + (month - 1) + delta
        if total < 0 { total = 0 }
        let newYear = total / 12
        let newMonth = (total % 12) + 1
        selectedMonth = String(format: "%04d-%02d", newYear, newMonth)
        syncDefaultCalendarDate()
    }

    func selectMonth(_ month: String) {
        selectedMonth = month
        syncDefaultCalendarDate()
    }

    func syncDefaultCalendarDate() {
        let monthRows = nonNeutralTransactions(in: selectedMonth)
        if !selectedCalendarDate.hasPrefix(selectedMonth) {
            if let latest = monthRows.first?.date {
                selectedCalendarDate = latest
            } else {
                selectedCalendarDate = "\(selectedMonth)-01"
            }
        }
    }

    // MARK: - Queries & Aggregations (exact parity with Mac app/reporting.py)

    func nonNeutralTransactions(in month: String) -> [BillTransaction] {
        activeTransactions.filter { $0.month == month && $0.direction != .neutral }
    }

    func monthSummary(for month: String) -> MonthSummary {
        let rows = activeTransactions.filter { $0.month == month }
        let daysInMonth = Self.numberOfDays(in: month)
        var daySpend: [String: Int] = [:]
        var daySide: [String: Int] = [:]
        var dayCount: [String: Int] = [:]

        var spendingTotal = 0
        var sideTotal = 0
        var yuebaoTotal = 0

        var catTotals: [String: Int] = [:]
        var catCounts: [String: Int] = [:]
        var subTotals: [String: [String: (cents: Int, count: Int)]] = [:]

        for row in rows {
            dayCount[row.date, default: 0] += 1

            if row.countsAsSpending && row.netCents > 0 {
                spendingTotal += row.netCents
                daySpend[row.date, default: 0] += row.netCents

                let major = row.effectiveCategory ?? "未分类"
                let sub = (major == "未分类") ? "未分类" : (row.effectiveSubcategory ?? "其他")
                catTotals[major, default: 0] += row.netCents
                catCounts[major, default: 0] += 1
                var subMap = subTotals[major] ?? [:]
                let cur = subMap[sub] ?? (0, 0)
                subMap[sub] = (cur.cents + row.netCents, cur.count + 1)
                subTotals[major] = subMap
            }

            if row.confirmedIncomeBucket == "外快" {
                sideTotal += row.amountCents
                daySide[row.date, default: 0] += row.amountCents
            } else if row.confirmedIncomeBucket == "余额宝收入" {
                yuebaoTotal += row.amountCents
            }
        }

        let categories: [CategoryTotal] = LedgerTheme.majorOrder.compactMap { major in
            let cents = catTotals[major] ?? 0
            let count = catCounts[major] ?? 0
            let ratio = spendingTotal > 0 ? Double(cents) / Double(spendingTotal) : 0
            let subs = (subTotals[major] ?? [:])
                .map { SubcategoryTotal(major: major, name: $0.key, cents: $0.value.cents, count: $0.value.count) }
                .sorted { $0.cents > $1.cents }
            return CategoryTotal(name: major, cents: cents, count: count, ratio: ratio, subcategories: subs)
        }

        var days: [DayAggregate] = []
        var maxDaily = 0
        for d in 1...daysInMonth {
            let dateStr = String(format: "%@-%02d", month, d)
            let spend = daySpend[dateStr] ?? 0
            if spend > maxDaily { maxDaily = spend }
            days.append(
                DayAggregate(
                    date: dateStr,
                    dayNumber: d,
                    spendingCents: spend,
                    sideIncomeCents: daySide[dateStr] ?? 0,
                    count: dayCount[dateStr] ?? 0
                )
            )
        }

        return MonthSummary(
            month: month,
            spendingCents: spendingTotal,
            sideIncomeCents: sideTotal,
            yuebaoIncomeCents: yuebaoTotal,
            transactionCount: rows.count,
            categories: categories,
            days: days,
            maxDailySpendCents: maxDaily
        )
    }

    func filteredTransactions(
        month: String,
        direction: DirectionFilter,
        platform: PlatformFilter,
        expenseCategory: String?,
        expenseSubcategory: String?,
        incomeBucket: String?,
        searchText: String
    ) -> [BillTransaction] {
        var rows = nonNeutralTransactions(in: month)

        switch direction {
        case .all:
            break
        case .out:
            rows = rows.filter { $0.direction == .out }
        case .in:
            rows = rows.filter { $0.direction == .in }
        }

        switch platform {
        case .all:
            break
        case .wechat:
            rows = rows.filter { $0.platform == "wechat" }
        case .alipay:
            rows = rows.filter { $0.platform == "alipay" }
        }

        if direction == .out, let cat = expenseCategory, !cat.isEmpty {
            rows = rows.filter { ($0.effectiveCategory ?? "未分类") == cat }
            if let sub = expenseSubcategory, !sub.isEmpty {
                rows = rows.filter { ($0.effectiveSubcategory ?? "未分类") == sub }
            }
        }

        if direction == .in, let bucket = incomeBucket, !bucket.isEmpty {
            rows = rows.filter {
                !$0.isOffsetRefundIncome && ($0.effectiveIncomeBucket ?? "待定") == bucket
            }
        }

        let needle = searchText.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if !needle.isEmpty {
            rows = rows.filter { tx in
                tx.merchant.lowercased().contains(needle)
                    || tx.description.lowercased().contains(needle)
                    || tx.remark.lowercased().contains(needle)
                    || tx.userNote.lowercased().contains(needle)
                    || (tx.effectiveCategory?.lowercased().contains(needle) ?? false)
                    || (tx.effectiveSubcategory?.lowercased().contains(needle) ?? false)
            }
        }

        return rows
    }

    func transactions(forDate date: String) -> [BillTransaction] {
        activeTransactions
            .filter { $0.date == date && $0.direction != .neutral }
            .sorted { $0.transactedAt < $1.transactedAt }
    }

    func orders(month: String, category: String, subcategory: String? = nil) -> [BillTransaction] {
        activeTransactions.filter { tx in
            guard tx.month == month, tx.countsAsSpending, tx.netCents > 0 else { return false }
            let major = tx.effectiveCategory ?? "未分类"
            if major != category { return false }
            if let subcategory, !subcategory.isEmpty {
                let sub = (major == "未分类") ? "未分类" : (tx.effectiveSubcategory ?? "其他")
                return sub == subcategory
            }
            return true
        }
    }

    // MARK: - Helpers

    static func numberOfDays(in month: String) -> Int {
        let parts = month.split(separator: "-")
        guard parts.count == 2, let y = Int(parts[0]), let m = Int(parts[1]) else { return 30 }
        var comps = DateComponents()
        comps.year = y
        comps.month = m
        comps.day = 1
        let cal = Calendar(identifier: .gregorian)
        guard let date = cal.date(from: comps),
              let range = cal.range(of: .day, in: .month, for: date) else { return 30 }
        return range.count
    }

    /// 0 = Sunday, 1 = Monday, ..., 6 = Saturday (matching Mac Sun-Sat calendar).
    static func firstWeekdayOffset(in month: String) -> Int {
        let parts = month.split(separator: "-")
        guard parts.count == 2, let y = Int(parts[0]), let m = Int(parts[1]) else { return 0 }
        var comps = DateComponents()
        comps.year = y
        comps.month = m
        comps.day = 1
        let cal = Calendar(identifier: .gregorian)
        guard let date = cal.date(from: comps) else { return 0 }
        return cal.component(.weekday, from: date) - 1
    }

    private func currentMonthString() -> String {
        let formatter = DateFormatter()
        formatter.dateFormat = "yyyy-MM"
        return formatter.string(from: Date())
    }
}
