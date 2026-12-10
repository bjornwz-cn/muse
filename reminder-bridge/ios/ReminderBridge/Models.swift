import Foundation

struct AlarmSpec: Codable, Hashable {
    /// 提前多少分钟响
    var minutesBefore: Int?
    /// 绝对提醒时间（ISO8601）
    var at: String?
}

/// 指令负载。按 type 选用字段，所有字段可选便于向前兼容。
struct CommandPayload: Codable, Hashable {
    var title: String? = nil
    var notes: String? = nil
    /// 提醒的到期时间（提醒事项）
    var dueAt: String? = nil
    /// 日程开始/结束（日历）
    var startAt: String? = nil
    var endAt: String? = nil
    var isAllDay: Bool? = nil
    var alarms: [AlarmSpec]? = nil
    /// 目标提醒列表名；不存在时回退默认列表
    var listName: String? = nil
    /// 目标日历名；不存在时回退默认日历
    var calendarName: String? = nil
    var location: String? = nil
    /// 更新/删除时必填：上一条回执返回的 EK 标识
    var targetId: String? = nil
}

struct BridgeCommand: Codable, Identifiable, Hashable {
    let id: String
    let device: String
    let type: String
    let payload: CommandPayload
    var createdAt: String? = nil
    var status: String? = nil
}

struct Receipt: Codable {
    let device: String
    let commandId: String
    /// ok | failed | skipped
    let status: String
    let ekIdentifier: String?
    let error: String?
    let executedAt: String
}

struct SyncResult: Identifiable {
    enum Status: String {
        case ok, failed, skipped
    }

    let id = UUID()
    let command: BridgeCommand
    let status: Status
    let message: String
    var ekIdentifier: String? = nil
    let at = Date()

    var title: String { command.payload.title ?? command.type }
    var timeText: String { at.formatted(date: .omitted, time: .shortened) }
}

enum SyncReason: String {
    case manual, foreground, background, shortcut, deepLink
}
