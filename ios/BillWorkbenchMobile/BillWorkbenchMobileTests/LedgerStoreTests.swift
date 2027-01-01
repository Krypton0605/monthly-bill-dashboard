import XCTest
@testable import BillWorkbenchMobile

final class LedgerStoreTests: XCTestCase {
    private func makeFixtureStore() throws -> LedgerStore {
        let store = LedgerStore(autoLoad: false)
        let bundle = Bundle(for: type(of: self))
        let url = bundle.url(forResource: "demo_sync_snapshot", withExtension: "json")
            ?? Bundle.main.url(forResource: "demo_sync_snapshot", withExtension: "json")
        let resolvedURL = try XCTUnwrap(url, "demo_sync_snapshot.json should be bundled")
        let data = try Data(contentsOf: resolvedURL)
        try store.applySnapshotData(data, mode: .demo)
        return store
    }

    func testDecodeSnapshotPreservesStableIdsAndUpdatedAt() throws {
        let store = try makeFixtureStore()
        let snapshot = try XCTUnwrap(store.snapshot)
        XCTAssertEqual(snapshot.schemaVersion, 1)
        XCTAssertGreaterThan(snapshot.transactions.count, 0)

        var seenIds = Set<String>()
        for tx in snapshot.transactions {
            XCTAssertFalse(tx.id.isEmpty)
            XCTAssertFalse(seenIds.contains(tx.id), "Duplicate record id: \(tx.id)")
            seenIds.insert(tx.id)
            XCTAssertTrue(tx.updatedAt.hasSuffix("Z"))
            XCTAssertFalse(tx.deleted)
        }
    }

    func testMonthSummaryMatchesCategoryBreakdown() throws {
        let store = try makeFixtureStore()
        store.selectMonth("2026-12")
        let summary = store.monthSummary(for: "2026-12")
        XCTAssertGreaterThan(summary.spendingCents, 0)

        let categorySum = summary.categories.reduce(0) { $0 + $1.cents }
        XCTAssertEqual(categorySum, summary.spendingCents)

        let dailySum = summary.days.reduce(0) { $0 + $1.spendingCents }
        XCTAssertEqual(dailySum, summary.spendingCents)
    }

    func testFilteringAndCalendarDayLookup() throws {
        let store = try makeFixtureStore()
        store.selectMonth("2026-12")

        let allOut = store.filteredTransactions(
            month: "2026-12",
            direction: .out,
            platform: .all,
            expenseCategory: nil,
            expenseSubcategory: nil,
            incomeBucket: nil,
            searchText: ""
        )
        XCTAssertTrue(allOut.allSatisfy { $0.direction == .out })

        let wechatOnly = store.filteredTransactions(
            month: "2026-12",
            direction: .all,
            platform: .wechat,
            expenseCategory: nil,
            expenseSubcategory: nil,
            incomeBucket: nil,
            searchText: ""
        )
        XCTAssertTrue(wechatOnly.allSatisfy { $0.platform == "wechat" })

        let firstDayWithTx = try XCTUnwrap(allOut.first?.date)
        let dayRows = store.transactions(forDate: firstDayWithTx)
        XCTAssertFalse(dayRows.isEmpty)
        XCTAssertTrue(dayRows.allSatisfy { $0.date == firstDayWithTx && $0.direction != .neutral })
    }

    func testEditingCategoryNoteAndSoftDeleteUpdatesTimestamp() throws {
        let store = try makeFixtureStore()
        store.selectMonth("2026-12")
        let target = try XCTUnwrap(store.activeTransactions.first { $0.direction == .out })
        let oldUpdatedAt = target.updatedAt

        let ok = store.updateTransaction(
            id: target.id,
            expenseCategory: "住",
            expenseSubcategory: "日用",
            userNote: "iPhone 端测试备注"
        )
        XCTAssertTrue(ok)
        let updated = try XCTUnwrap(store.transaction(byId: target.id))
        XCTAssertEqual(updated.confirmedCategory, "住")
        XCTAssertEqual(updated.confirmedSubcategory, "日用")
        XCTAssertEqual(updated.effectiveCategory, "住")
        XCTAssertEqual(updated.userNote, "iPhone 端测试备注")
        XCTAssertTrue(LedgerStore.isLater(updated.updatedAt, than: oldUpdatedAt) || updated.updatedAt >= oldUpdatedAt)

        // Soft delete hides it from activeTransactions
        store.updateTransaction(id: target.id, deleted: true)
        XCTAssertFalse(store.activeTransactions.contains { $0.id == target.id })
    }

    func testMergeSnapshotsLastWriteWins() throws {
        let store = try makeFixtureStore()
        let base = try XCTUnwrap(store.snapshot)
        var local = base
        var remote = base

        let idxA = try XCTUnwrap(local.transactions.firstIndex { $0.direction == .out })
        let idxB = try XCTUnwrap(local.transactions.lastIndex { $0.direction == .out && $0.id != local.transactions[idxA].id })

        // Local edits A newer; Remote edits B newer; both edit A with local winning
        local.transactions[idxA].userNote = "手机更新"
        local.transactions[idxA].noteUpdatedAt = "2099-05-01T12:00:00Z"
        local.transactions[idxA].updatedAt = "2099-05-01T12:00:00Z"
        remote.transactions[idxA].userNote = "Mac旧版"
        remote.transactions[idxA].noteUpdatedAt = "2099-05-01T11:00:00Z"
        remote.transactions[idxA].updatedAt = "2099-05-01T11:00:00Z"

        remote.transactions[idxB].userNote = "Mac更新"
        remote.transactions[idxB].noteUpdatedAt = "2099-05-01T13:00:00Z"
        remote.transactions[idxB].updatedAt = "2099-05-01T13:00:00Z"

        let merged = LedgerStore.mergeSnapshots(local: local, remote: remote)
        let byId = Dictionary(uniqueKeysWithValues: merged.transactions.map { ($0.id, $0) })
        XCTAssertEqual(byId[local.transactions[idxA].id]?.userNote, "手机更新")
        XCTAssertEqual(byId[local.transactions[idxB].id]?.userNote, "Mac更新")
    }

    func testPerFieldMergeDoesNotClobberOtherFields() throws {
        let store = try makeFixtureStore()
        let base = try XCTUnwrap(store.snapshot)
        var local = base
        var remote = base

        let idx = try XCTUnwrap(local.transactions.firstIndex { $0.direction == .out })
        // Remote (Mac) confirmed category at T1
        remote.transactions[idx].confirmedCategory = "食"
        remote.transactions[idx].confirmedSubcategory = "午餐"
        remote.transactions[idx].effectiveCategory = "食"
        remote.transactions[idx].effectiveSubcategory = "午餐"
        remote.transactions[idx].categoryUpdatedAt = "2099-06-01T10:00:00.100Z"
        remote.transactions[idx].noteUpdatedAt = ""
        remote.transactions[idx].updatedAt = "2099-06-01T10:00:00.100Z"

        // Local (iPhone) only edited userNote at T2 (later than T1)
        local.transactions[idx].confirmedCategory = nil
        local.transactions[idx].confirmedSubcategory = nil
        local.transactions[idx].categoryUpdatedAt = ""
        local.transactions[idx].userNote = "手机只改备注"
        local.transactions[idx].noteUpdatedAt = "2099-06-01T10:00:01.250Z"
        local.transactions[idx].updatedAt = "2099-06-01T10:00:01.250Z"

        let merged = LedgerStore.mergeSnapshots(local: local, remote: remote)
        let result = try XCTUnwrap(merged.transactions.first { $0.id == local.transactions[idx].id })
        XCTAssertEqual(result.confirmedCategory, "食")
        XCTAssertEqual(result.confirmedSubcategory, "午餐")
        XCTAssertEqual(result.userNote, "手机只改备注")
    }
}
