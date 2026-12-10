import Foundation

/// 记录已执行的指令，避免网络重试导致重复写入。
/// key = 指令 id，value = EventKit 标识（删除类指令为空串）。
final class ProcessedStore {
    private let storageKey = "bridge.processed.v1"
    private let limit = 500
    private var map: [String: String]

    init() {
        map = UserDefaults.standard.dictionary(forKey: storageKey) as? [String: String] ?? [:]
    }

    func contains(_ commandId: String) -> Bool {
        map[commandId] != nil
    }

    func identifier(for commandId: String) -> String? {
        guard let value = map[commandId], !value.isEmpty else { return nil }
        return value
    }

    func mark(_ commandId: String, ekIdentifier: String?) {
        map[commandId] = ekIdentifier ?? ""
        if map.count > limit {
            // 简单裁剪：字典无序，保留最近写入的部分即可
            let overflow = map.count - limit
            let staleKeys = Array(map.keys.prefix(overflow))
            for key in staleKeys {
                map.removeValue(forKey: key)
            }
        }
        UserDefaults.standard.set(map, forKey: storageKey)
    }
}
