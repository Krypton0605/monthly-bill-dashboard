import SwiftUI
import UIKit

@main
struct BillWorkbenchMobileApp: App {
    @StateObject private var store = LedgerStore()

    init() {
        configureAppearance()
    }

    var body: some Scene {
        WindowGroup {
            RootTabView(store: store)
                .preferredColorScheme(.light)
        }
    }

    private func configureAppearance() {
        let tabAppearance = UITabBarAppearance()
        tabAppearance.configureWithOpaqueBackground()
        tabAppearance.backgroundColor = UIColor(red: 0xFB / 255.0, green: 0xF6 / 255.0, blue: 0xEC / 255.0, alpha: 0.96)
        tabAppearance.shadowColor = UIColor(red: 0xDD / 255.0, green: 0xCF / 255.0, blue: 0xB8 / 255.0, alpha: 1.0)
        UITabBar.appearance().standardAppearance = tabAppearance
        UITabBar.appearance().scrollEdgeAppearance = tabAppearance
    }
}
