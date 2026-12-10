import Foundation

/// 兼容三种时间写法：
/// - 2026-12-11T10:00:00+08:00
/// - 2026-12-11T02:00:00Z
/// - 2026-12-11（全天）
enum DateParser {
    private static let isoWithFraction: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return f
    }()

    private static let iso: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        return f
    }()

    private static let dayOnly: DateFormatter = {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = "yyyy-MM-dd"
        f.timeZone = .current
        return f
    }()

    static func parse(_ raw: String?) -> Date? {
        guard let raw, !raw.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            return nil
        }
        let value = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        return isoWithFraction.date(from: value)
            ?? iso.date(from: value)
            ?? dayOnly.date(from: value)
    }

    static func isoNow() -> String {
        ISO8601DateFormatter().string(from: Date())
    }
}
