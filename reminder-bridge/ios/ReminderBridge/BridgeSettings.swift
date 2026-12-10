import Foundation

struct BridgeSettings: Codable, Equatable {
    var baseURL: String = ""
    var deviceId: String = ""
    var token: String = ""

    static let storageKey = "bridge.settings.v1"

    var isConfigured: Bool {
        guard let url = URL(string: baseURL), url.scheme == "https" || url.scheme == "http" else {
            return false
        }
        return !deviceId.isEmpty && !token.isEmpty
    }

    static func load() -> BridgeSettings {
        guard let data = UserDefaults.standard.data(forKey: storageKey),
              let settings = try? JSONDecoder().decode(BridgeSettings.self, from: data) else {
            return BridgeSettings()
        }
        return settings
    }

    func save() {
        if let data = try? JSONEncoder().encode(self) {
            UserDefaults.standard.set(data, forKey: Self.storageKey)
        }
    }
}
