import Foundation
import EventKit

enum EventKitError: LocalizedError {
    case accessDenied
    case unsupportedType(String)
    case missingTitle
    case badDate(String)
    case missingTarget
    case notFound(String)
    case saveFailed(String)

    var errorDescription: String? {
        switch self {
        case .accessDenied:
            return "没有提醒事项/日历权限，请到 设置 > 隐私与安全性 中开启"
        case .unsupportedType(let t):
            return "不支持的指令类型：\(t)"
        case .missingTitle:
            return "标题为空"
        case .badDate(let raw):
            return "时间无法解析：\(raw)"
        case .missingTarget:
            return "更新/删除缺少 targetId"
        case .notFound(let id):
            return "找不到对应事项：\(id)"
        case .saveFailed(let message):
            return "写入失败：\(message)"
        }
    }
}

struct ExecutionResult {
    var ekIdentifier: String?
    var summary: String
}

@MainActor
final class EventKitService {
    private let store = EKEventStore()

    // MARK: - 权限

    func requestAccessIfNeeded() async throws {
        if #available(iOS 17.0, *) {
            let reminders = try await store.requestFullAccessToReminders()
            let events = try await store.requestFullAccessToEvents()
            if !reminders && !events { throw EventKitError.accessDenied }
        } else {
            let reminders = try await store.requestAccess(to: .reminder)
            let events = try await store.requestAccess(to: .event)
            if !reminders && !events { throw EventKitError.accessDenied }
        }
    }

    func hasAccess() -> Bool {
        let reminderStatus = EKEventStore.authorizationStatus(for: .reminder)
        let eventStatus = EKEventStore.authorizationStatus(for: .event)
        if #available(iOS 17.0, *) {
            return reminderStatus == .fullAccess || eventStatus == .fullAccess
        } else {
            return reminderStatus == .authorized || eventStatus == .authorized
        }
    }

    private func requireAccess(_ type: EKEntityType) throws {
        let status = EKEventStore.authorizationStatus(for: type)
        if #available(iOS 17.0, *) {
            guard status == .fullAccess else { throw EventKitError.accessDenied }
        } else {
            guard status == .authorized else { throw EventKitError.accessDenied }
        }
    }

    // MARK: - 分发

    func execute(_ command: BridgeCommand) throws -> ExecutionResult {
        switch command.type {
        case "reminder.create":
            return try createReminder(command.payload)
        case "reminder.update":
            return try updateReminder(command.payload)
        case "reminder.delete":
            return try deleteItem(command.payload, expectReminder: true)
        case "event.create":
            return try createEvent(command.payload)
        case "event.update":
            return try updateEvent(command.payload)
        case "event.delete":
            return try deleteItem(command.payload, expectReminder: false)
        default:
            throw EventKitError.unsupportedType(command.type)
        }
    }

    // MARK: - 提醒事项

    private func createReminder(_ payload: CommandPayload) throws -> ExecutionResult {
        try requireAccess(.reminder)
        guard let title = payload.title?.trimmingCharacters(in: .whitespacesAndNewlines),
              !title.isEmpty else {
            throw EventKitError.missingTitle
        }

        let reminder = EKReminder(eventStore: store)
        reminder.title = title
        reminder.notes = payload.notes
        reminder.calendar = reminderCalendar(named: payload.listName)
        applyDueDate(to: reminder, payload: payload)
        applyAlarms(to: reminder, specs: payload.alarms)

        do {
            try store.save(reminder, commit: true)
        } catch {
            throw EventKitError.saveFailed(error.localizedDescription)
        }

        let list = reminder.calendar?.title ?? "默认列表"
        return ExecutionResult(
            ekIdentifier: reminder.calendarItemIdentifier,
            summary: "已创建提醒「\(title)」→ \(list)"
        )
    }

    private func updateReminder(_ payload: CommandPayload) throws -> ExecutionResult {
        try requireAccess(.reminder)
        guard let targetId = payload.targetId, !targetId.isEmpty else {
            throw EventKitError.missingTarget
        }
        guard let reminder = store.calendarItem(withIdentifier: targetId) as? EKReminder else {
            throw EventKitError.notFound(targetId)
        }

        if let title = payload.title, !title.trimmingCharacters(in: .whitespaces).isEmpty {
            reminder.title = title
        }
        if let notes = payload.notes { reminder.notes = notes }
        if payload.dueAt != nil { applyDueDate(to: reminder, payload: payload) }
        if let alarms = payload.alarms {
            reminder.alarms?.forEach { reminder.removeAlarm($0) }
            applyAlarms(to: reminder, specs: alarms)
        }

        do {
            try store.save(reminder, commit: true)
        } catch {
            throw EventKitError.saveFailed(error.localizedDescription)
        }
        return ExecutionResult(
            ekIdentifier: reminder.calendarItemIdentifier,
            summary: "已更新提醒「\(reminder.title ?? "")」"
        )
    }

    // MARK: - 日历

    private func createEvent(_ payload: CommandPayload) throws -> ExecutionResult {
        try requireAccess(.event)
        guard let title = payload.title?.trimmingCharacters(in: .whitespacesAndNewlines),
              !title.isEmpty else {
            throw EventKitError.missingTitle
        }
        guard let startRaw = payload.startAt, let start = DateParser.parse(startRaw) else {
            throw EventKitError.badDate(payload.startAt ?? "nil")
        }
        let end: Date
        if let endRaw = payload.endAt {
            guard let parsed = DateParser.parse(endRaw) else {
                throw EventKitError.badDate(endRaw)
            }
            end = parsed
        } else {
            end = start.addingTimeInterval(3600)
        }
        guard end >= start else { throw EventKitError.badDate(payload.endAt ?? "nil") }

        let event = EKEvent(eventStore: store)
        event.title = title
        event.startDate = start
        event.endDate = end
        event.isAllDay = payload.isAllDay ?? false
        event.calendar = eventCalendar(named: payload.calendarName)
        event.location = payload.location
        event.notes = payload.notes
        applyAlarms(to: event, specs: payload.alarms)

        do {
            try store.save(event, span: .thisEvent, commit: true)
        } catch {
            throw EventKitError.saveFailed(error.localizedDescription)
        }

        let calendarName = event.calendar?.title ?? "默认日历"
        return ExecutionResult(
            ekIdentifier: event.calendarItemIdentifier,
            summary: "已创建日程「\(title)」→ \(calendarName)"
        )
    }

    private func updateEvent(_ payload: CommandPayload) throws -> ExecutionResult {
        try requireAccess(.event)
        guard let targetId = payload.targetId, !targetId.isEmpty else {
            throw EventKitError.missingTarget
        }
        guard let event = store.calendarItem(withIdentifier: targetId) as? EKEvent else {
            throw EventKitError.notFound(targetId)
        }

        if let title = payload.title, !title.trimmingCharacters(in: .whitespaces).isEmpty {
            event.title = title
        }
        if let startRaw = payload.startAt {
            guard let start = DateParser.parse(startRaw) else { throw EventKitError.badDate(startRaw) }
            event.startDate = start
        }
        if let endRaw = payload.endAt {
            guard let end = DateParser.parse(endRaw) else { throw EventKitError.badDate(endRaw) }
            event.endDate = end
        }
        if let location = payload.location { event.location = location }
        if let notes = payload.notes { event.notes = notes }
        if let isAllDay = payload.isAllDay { event.isAllDay = isAllDay }
        if let alarms = payload.alarms {
            event.alarms?.forEach { event.removeAlarm($0) }
            applyAlarms(to: event, specs: alarms)
        }

        do {
            try store.save(event, span: .thisEvent, commit: true)
        } catch {
            throw EventKitError.saveFailed(error.localizedDescription)
        }
        return ExecutionResult(
            ekIdentifier: event.calendarItemIdentifier,
            summary: "已更新日程「\(event.title ?? "")」"
        )
    }

    private func deleteItem(_ payload: CommandPayload, expectReminder: Bool) throws -> ExecutionResult {
        guard let targetId = payload.targetId, !targetId.isEmpty else {
            throw EventKitError.missingTarget
        }
        guard let item = store.calendarItem(withIdentifier: targetId) else {
            throw EventKitError.notFound(targetId)
        }
        let isReminder = item is EKReminder
        guard isReminder == expectReminder else { throw EventKitError.notFound(targetId) }

        let title = (item as? EKReminder)?.title ?? (item as? EKEvent)?.title ?? targetId
        do {
            if let reminder = item as? EKReminder {
                try store.remove(reminder, commit: true)
            } else if let event = item as? EKEvent {
                try store.remove(event, span: .thisEvent, commit: true)
            } else {
                throw EventKitError.notFound(targetId)
            }
        } catch let error as EventKitError {
            throw error
        } catch {
            throw EventKitError.saveFailed(error.localizedDescription)
        }
        return ExecutionResult(ekIdentifier: targetId, summary: "已删除「\(title)」")
    }

    // MARK: - 公共辅助

    private func applyDueDate(to reminder: EKReminder, payload: CommandPayload) {
        guard let raw = payload.dueAt, let date = DateParser.parse(raw) else { return }
        var components = Calendar.current.dateComponents(
            [.year, .month, .day, .hour, .minute],
            from: date
        )
        components.timeZone = TimeZone.current
        if payload.isAllDay == true {
            components.hour = nil
            components.minute = nil
        }
        reminder.dueDateComponents = components
    }

    private func applyAlarms(to item: EKReminder, specs: [AlarmSpec]?) {
        guard let specs else { return }
        for spec in specs {
            if let minutes = spec.minutesBefore {
                item.addAlarm(EKAlarm(relativeOffset: -Double(minutes) * 60))
            } else if let raw = spec.at, let date = DateParser.parse(raw) {
                item.addAlarm(EKAlarm(absoluteDate: date))
            }
        }
    }

    private func applyAlarms(to item: EKEvent, specs: [AlarmSpec]?) {
        guard let specs else { return }
        for spec in specs {
            if let minutes = spec.minutesBefore {
                item.addAlarm(EKAlarm(relativeOffset: -Double(minutes) * 60))
            } else if let raw = spec.at, let date = DateParser.parse(raw) {
                item.addAlarm(EKAlarm(absoluteDate: date))
            }
        }
    }

    private func reminderCalendar(named name: String?) -> EKCalendar? {
        let calendars = store.calendars(for: .reminder)
        if let name, let match = calendars.first(where: { $0.title == name }) {
            return match
        }
        return store.defaultCalendarForNewReminders() ?? calendars.first
    }

    private func eventCalendar(named name: String?) -> EKCalendar? {
        let calendars = store.calendars(for: .event)
        if let name, let match = calendars.first(where: { $0.title == name }) {
            return match
        }
        return store.defaultCalendarForNewEvents ?? calendars.first
    }
}
