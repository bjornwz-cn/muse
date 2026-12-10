import AppIntents

/// 让「快捷指令」和 Siri 能主动触发一次同步。
/// 这样即使后台刷新被系统推迟，也能用「每小时」自动化兜底。
struct SyncNowIntent: AppIntent {
    static var title: LocalizedStringResource = "同步日程到提醒事项"
    static var description = IntentDescription("从提醒桥拉取云端排好的日程和提醒，写入本机提醒事项/日历。")
    static var openAppWhenRun: Bool = false

    @MainActor
    func perform() async throws -> some IntentResult & ProvidesDialog {
        let store = AppStore()
        await store.sync(reason: .shortcut)

        if let error = store.lastError {
            return .result(dialog: "同步没有完成：\(error)")
        }
        let written = store.results.filter { $0.status == .ok }.count
        if written > 0 {
            return .result(dialog: "已写入 \(written) 条提醒或日程。")
        }
        return .result(dialog: "没有待写入的内容。")
    }
}

struct ReminderBridgeShortcuts: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(
            intent: SyncNowIntent(),
            phrases: [
                "用 \(.applicationName) 同步日程",
                "让 \(.applicationName) 更新提醒",
            ],
            shortTitle: "同步日程",
            systemImageName: "arrow.triangle.2.circlepath"
        )
    }
}
