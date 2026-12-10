import Foundation
import BackgroundTasks

@MainActor
final class AppStore: ObservableObject {
    static let backgroundTaskId = "com.bjorn.reminderbridge.sync"
    private static let lastSyncKey = "bridge.lastSync.v1"

    @Published var settings: BridgeSettings
    @Published var isSyncing = false
    @Published var authGranted: Bool?
    @Published var lastSync: Date?
    @Published var lastError: String?
    @Published var results: [SyncResult] = []

    private let eventKit = EventKitService()
    private let processed = ProcessedStore()

    init() {
        settings = BridgeSettings.load()
        lastSync = UserDefaults.standard.object(forKey: Self.lastSyncKey) as? Date
        authGranted = eventKit.hasAccess()
    }

    var authText: String {
        guard let authGranted else { return "未知" }
        return authGranted ? "已授权" : "未授权"
    }

    var lastSyncText: String {
        guard let lastSync else { return "从未同步" }
        return lastSync.formatted(date: .abbreviated, time: .shortened)
    }

    // MARK: - 配置

    func saveSettings(_ newSettings: BridgeSettings) {
        var cleaned = newSettings
        cleaned.baseURL = cleaned.baseURL.trimmingCharacters(in: .whitespacesAndNewlines)
        cleaned.deviceId = cleaned.deviceId.trimmingCharacters(in: .whitespacesAndNewlines)
        cleaned.token = cleaned.token.trimmingCharacters(in: .whitespacesAndNewlines)
        if cleaned.baseURL.hasSuffix("/") {
            cleaned.baseURL.removeLast()
        }
        cleaned.save()
        settings = cleaned
    }

    func refreshAuthStatus() {
        authGranted = eventKit.hasAccess()
    }

    func requestAccess() async {
        do {
            try await eventKit.requestAccessIfNeeded()
            authGranted = eventKit.hasAccess()
            lastError = nil
        } catch {
            authGranted = false
            lastError = error.localizedDescription
        }
    }

    func checkHealth(_ candidate: BridgeSettings) async -> String {
        guard let url = URL(string: candidate.baseURL) else { return "地址格式不正确" }
        do {
            try await APIClient(
                baseURL: url,
                deviceId: candidate.deviceId,
                token: candidate.token
            ).health()
            return "连接正常"
        } catch {
            return "连接失败：\(error.localizedDescription)"
        }
    }

    // MARK: - 同步

    func sync(reason: SyncReason) async {
        refreshAuthStatus()
        guard settings.isConfigured else {
            lastError = "请先在设置里填写服务地址、设备标识和令牌"
            return
        }
        guard !isSyncing else { return }
        guard let url = URL(string: settings.baseURL) else {
            lastError = "服务地址格式不正确"
            return
        }

        isSyncing = true
        defer { isSyncing = false }

        let api = APIClient(baseURL: url, deviceId: settings.deviceId, token: settings.token)
        var batch: [SyncResult] = []

        do {
            let commands = try await api.fetchCommands()
            for command in commands {
                let result: SyncResult
                if processed.contains(command.id) {
                    result = SyncResult(
                        command: command,
                        status: .skipped,
                        message: "此前已处理过，跳过以免重复",
                        ekIdentifier: processed.identifier(for: command.id)
                    )
                } else {
                    do {
                        let execution = try eventKit.execute(command)
                        processed.mark(command.id, ekIdentifier: execution.ekIdentifier)
                        result = SyncResult(
                            command: command,
                            status: .ok,
                            message: execution.summary,
                            ekIdentifier: execution.ekIdentifier
                        )
                    } catch {
                        result = SyncResult(
                            command: command,
                            status: .failed,
                            message: error.localizedDescription
                        )
                    }
                }

                let receipt = Receipt(
                    device: settings.deviceId,
                    commandId: command.id,
                    status: result.status.rawValue,
                    ekIdentifier: result.ekIdentifier,
                    error: result.status == .failed ? result.message : nil,
                    executedAt: DateParser.isoNow()
                )
                // 回执失败不影响后续指令；下次同步会因本地已标记而跳过重复写入
                try? await api.sendReceipt(receipt)
                batch.append(result)
            }

            lastSync = Date()
            UserDefaults.standard.set(lastSync, forKey: Self.lastSyncKey)
            if !batch.isEmpty {
                results = Array((batch + results).prefix(50))
            }
            lastError = nil
        } catch {
            lastError = error.localizedDescription
        }

        scheduleBackgroundRefresh()
    }

    // MARK: - 后台刷新

    func scheduleBackgroundRefresh() {
        let request = BGAppRefreshTaskRequest(identifier: Self.backgroundTaskId)
        request.earliestBeginDate = Date(timeIntervalSinceNow: 15 * 60)
        do {
            try BGTaskScheduler.shared.submit(request)
        } catch {
            // 模拟器或未声明后台能力时会抛错，不影响前台使用
        }
    }

    // MARK: - 本地测试

    func createLocalTestReminder() {
        Task {
            do {
                try await eventKit.requestAccessIfNeeded()
                authGranted = eventKit.hasAccess()
                let payload = CommandPayload(
                    title: "提醒桥测试",
                    notes: "由 App 本地直接写入，用于验证权限和列表",
                    dueAt: ISO8601DateFormatter().string(from: Date().addingTimeInterval(300)),
                    isAllDay: false,
                    alarms: [AlarmSpec(minutesBefore: 0, at: nil)]
                )
                let command = BridgeCommand(
                    id: "local-\(UUID().uuidString)",
                    device: settings.deviceId,
                    type: "reminder.create",
                    payload: payload
                )
                let execution = try eventKit.execute(command)
                results = [
                    SyncResult(
                        command: command,
                        status: .ok,
                        message: execution.summary,
                        ekIdentifier: execution.ekIdentifier
                    )
                ] + results
                lastError = nil
            } catch {
                lastError = error.localizedDescription
            }
        }
    }

    // MARK: - 深链

    func handleURL(_ url: URL) {
        guard url.scheme == "reminderbridge" else { return }
        switch url.host {
        case "sync":
            Task { await sync(reason: .deepLink) }
        case "setup":
            var updated = settings
            let components = URLComponents(url: url, resolvingAgainstBaseURL: false)
            for item in components?.queryItems ?? [] {
                switch item.name {
                case "url": updated.baseURL = item.value ?? updated.baseURL
                case "device": updated.deviceId = item.value ?? updated.deviceId
                case "token": updated.token = item.value ?? updated.token
                default: break
                }
            }
            saveSettings(updated)
            Task { await sync(reason: .deepLink) }
        default:
            break
        }
    }
}
