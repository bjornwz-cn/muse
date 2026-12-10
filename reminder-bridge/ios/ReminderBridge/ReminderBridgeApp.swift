import SwiftUI

@main
struct ReminderBridgeApp: App {
    @StateObject private var store = AppStore()

    var body: some Scene {
        WindowGroup {
            ContentView()
                .environmentObject(store)
        }
        .backgroundTask(.appRefresh(AppStore.backgroundTaskId)) {
            await store.sync(reason: .background)
        }
    }
}
