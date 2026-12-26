import SwiftUI

struct RootTabView: View {
    @ObservedObject var store: LedgerStore
    @State private var selectedTab: Int = 0
    @State private var showDataSourceSheet: Bool = false

    var body: some View {
        TabView(selection: $selectedTab) {
            OverviewView(store: store, showDataSourceSheet: $showDataSourceSheet)
                .tabItem {
                    Label("总览", systemImage: "chart.pie.fill")
                }
                .tag(0)

            LedgerListView(store: store, showDataSourceSheet: $showDataSourceSheet)
                .tabItem {
                    Label("清单", systemImage: "list.bullet.rectangle.portrait.fill")
                }
                .tag(1)

            CalendarView(store: store, showDataSourceSheet: $showDataSourceSheet)
                .tabItem {
                    Label("日历", systemImage: "calendar")
                }
                .tag(2)
        }
        .tint(LedgerTheme.seal)
        .sheet(isPresented: $showDataSourceSheet) {
            DataSourceSheet(store: store)
                .presentationDetents([.medium, .large])
        }
    }
}
