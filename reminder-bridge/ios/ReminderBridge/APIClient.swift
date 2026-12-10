import Foundation

enum APIError: LocalizedError {
    case invalidURL
    case invalidResponse
    case http(Int, String)

    var errorDescription: String? {
        switch self {
        case .invalidURL:
            return "服务地址格式不正确"
        case .invalidResponse:
            return "服务返回了无法识别的响应"
        case .http(let code, let body):
            let detail = body.isEmpty ? "" : "：\(body)"
            return "服务返回 HTTP \(code)\(detail)"
        }
    }
}

struct APIClient {
    let baseURL: URL
    let deviceId: String
    let token: String

    func health() async throws {
        _ = try await request("health", method: "GET")
    }

    func fetchCommands(limit: Int = 50) async throws -> [BridgeCommand] {
        let data = try await request(
            "v1/commands",
            method: "GET",
            query: [
                URLQueryItem(name: "device", value: deviceId),
                URLQueryItem(name: "limit", value: String(limit)),
            ]
        )
        struct Response: Decodable {
            let ok: Bool
            let commands: [BridgeCommand]?
        }
        let decoded = try JSONDecoder().decode(Response.self, from: data)
        guard decoded.ok else { throw APIError.invalidResponse }
        return decoded.commands ?? []
    }

    func sendReceipt(_ receipt: Receipt) async throws {
        let body = try JSONEncoder().encode(receipt)
        _ = try await request("v1/receipts", method: "POST", body: body)
    }

    private func request(
        _ path: String,
        method: String,
        query: [URLQueryItem] = [],
        body: Data? = nil
    ) async throws -> Data {
        guard var components = URLComponents(
            url: baseURL.appendingPathComponent(path),
            resolvingAgainstBaseURL: false
        ) else {
            throw APIError.invalidURL
        }
        if !query.isEmpty { components.queryItems = query }
        guard let url = components.url else { throw APIError.invalidURL }

        var request = URLRequest(url: url)
        request.httpMethod = method
        request.timeoutInterval = 20
        request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        if let body {
            request.httpBody = body
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }

        let (data, response) = try await URLSession.shared.data(for: request)
        let code = (response as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(code) else {
            let text = String(data: data.prefix(500), encoding: .utf8) ?? ""
            throw APIError.http(code, text)
        }
        return data
    }
}
