import Foundation

/// 翻译引擎（与 Android 版同链路）：
/// 默认大模型首选（LlmTranslate）→ 微软（Edge 免费通道）→ 谷歌 gtx 兜底；
/// 设置里可选微软/谷歌优先（两者互为兜底），或 DeepL（需 Key，失败回落微软→谷歌）。
enum Translator {
    static func translate(_ text: String, from: String, to: String) async throws -> String {
        let provider = AppSettings.provider

        if provider == "deepl" && !AppSettings.deeplKey.isEmpty {
            if let r = try? await deepl(text, from: from, to: to) { return r }
            // DeepL 失败回落到下面的大模型→微软→谷歌链
        }
        if provider == "google" {
            if let r = try? await google(text, from: from, to: to) { return r }
            if let r = await microsoft(text, from: from, to: to) { return r }
            throw err("翻译失败：谷歌与微软通道均不可用")
        }
        if provider == "microsoft" {
            if let r = await microsoft(text, from: from, to: to) { return r }
            if let r = try? await google(text, from: from, to: to) { return r }
            throw err("翻译失败：微软与谷歌通道均不可用")
        }
        // 默认 llm 链：大模型 → 微软 → 谷歌
        if let r = await LlmTranslate.translate(text, from: from, to: to) {
            LlmTranslate.notePair(src: text, dst: r)
            return r
        }
        if let r = await microsoft(text, from: from, to: to) { return r }
        if let r = try? await google(text, from: from, to: to) { return r }
        throw err("翻译失败：所有通道均不可用")
    }

    // ——— 微软翻译（Edge 免费通道）：先取短期令牌（约 10 分钟），再调 Translator API ———
    private static var msToken: String?
    private static var msTokenExp: Date = .distantPast
    private static let msLock = NSLock()

    private static func msLang(_ c: String) -> String? {
        switch c {
        case "auto": return nil
        case "zh": return "zh-Hans"
        default: return c // en/ja/ko 相同
        }
    }

    private static func fetchMsToken() async -> String? {
        guard let url = URL(string: "https://edge.microsoft.com/translate/auth") else { return nil }
        var req = URLRequest(url: url)
        req.timeoutInterval = 5
        req.setValue("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36 Edg/120.0",
                     forHTTPHeaderField: "User-Agent")
        guard let (data, resp) = try? await URLSession.shared.data(for: req),
              (resp as? HTTPURLResponse)?.statusCode == 200,
              let t = String(data: data, encoding: .utf8)?
                .trimmingCharacters(in: .whitespacesAndNewlines),
              t.count >= 20 else { return nil }
        msLock.lock()
        msToken = t
        msTokenExp = Date().addingTimeInterval(8 * 60)
        msLock.unlock()
        return t
    }

    private static func microsoft(_ text: String, from: String, to: String) async -> String? {
        msLock.lock()
        var token = Date() < msTokenExp ? msToken : nil
        msLock.unlock()
        if token == nil { token = await fetchMsToken() }
        guard let tok = token else { return nil }
        if let r = await msCall(text, from: from, to: to, token: tok) { return r }
        // 令牌可能被提前作废：强刷一次再试
        guard let t2 = await fetchMsToken() else { return nil }
        return await msCall(text, from: from, to: to, token: t2)
    }

    private static func msCall(_ text: String, from: String, to: String, token: String) async -> String? {
        var comps = URLComponents(string: "https://api.cognitive.microsofttranslator.com/translate")!
        var items = [URLQueryItem(name: "api-version", value: "3.0")]
        if let f = msLang(from) { items.append(URLQueryItem(name: "from", value: f)) }
        items.append(URLQueryItem(name: "to", value: msLang(to) ?? "en"))
        comps.queryItems = items
        guard let url = comps.url else { return nil }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.timeoutInterval = 5
        req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: [["Text": text]])
        guard let (data, resp) = try? await URLSession.shared.data(for: req),
              (resp as? HTTPURLResponse)?.statusCode == 200,
              let arr = try? JSONSerialization.jsonObject(with: data) as? [[String: Any]],
              let translations = arr.first?["translations"] as? [[String: Any]],
              let t = translations.first?["text"] as? String, !t.isEmpty else { return nil }
        return t
    }

    // ——— 谷歌免费 gtx 接口（与 Android 版同参数）———
    private static func google(_ text: String, from: String, to: String) async throws -> String {
        var comps = URLComponents(string: "https://translate.googleapis.com/translate_a/single")!
        comps.queryItems = [
            URLQueryItem(name: "client", value: "gtx"),
            URLQueryItem(name: "sl", value: from),
            URLQueryItem(name: "tl", value: to),
            URLQueryItem(name: "dt", value: "t"),
            URLQueryItem(name: "q", value: text),
        ]
        var req = URLRequest(url: comps.url!)
        req.timeoutInterval = 5
        req.setValue("Mozilla/5.0", forHTTPHeaderField: "User-Agent")
        let (data, _) = try await URLSession.shared.data(for: req)
        guard let root = try JSONSerialization.jsonObject(with: data) as? [Any],
              let segs = root.first as? [Any] else { throw err("谷歌翻译返回异常") }
        let out = segs.compactMap { ($0 as? [Any])?.first as? String }.joined()
        if out.isEmpty { throw err("谷歌翻译返回为空") }
        return out
    }

    // ——— DeepL（可选，需 Key；:fx 结尾走免费端点）———
    private static func deepl(_ text: String, from: String, to: String) async throws -> String {
        let key = AppSettings.deeplKey
        let host = key.hasSuffix(":fx") ? "https://api-free.deepl.com" : "https://api.deepl.com"
        var req = URLRequest(url: URL(string: "\(host)/v2/translate")!)
        req.httpMethod = "POST"
        req.timeoutInterval = 5
        req.setValue("DeepL-Auth-Key \(key)", forHTTPHeaderField: "Authorization")
        req.setValue("application/x-www-form-urlencoded", forHTTPHeaderField: "Content-Type")
        let body = "text=\(enc(text))&source_lang=\(deeplLang(from, isTarget: false))&target_lang=\(deeplLang(to, isTarget: true))"
        req.httpBody = body.data(using: .utf8)
        let (data, _) = try await URLSession.shared.data(for: req)
        guard let root = try JSONSerialization.jsonObject(with: data) as? [String: Any],
              let arr = root["translations"] as? [[String: Any]],
              let first = arr.first?["text"] as? String else { throw err("DeepL 返回异常") }
        return first
    }

    private static func deeplLang(_ c: String, isTarget: Bool) -> String {
        switch c {
        case "zh": return isTarget ? "ZH-HANS" : "ZH"
        case "en": return isTarget ? "EN-US" : "EN"
        case "ja": return "JA"
        case "ko": return "KO"
        default: return c.uppercased()
        }
    }

    private static func enc(_ s: String) -> String {
        s.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? s
    }
    private static func err(_ m: String) -> NSError {
        NSError(domain: "Translator", code: 1, userInfo: [NSLocalizedDescriptionKey: m])
    }
}
