import Foundation

/// 大模型上下文翻译（OpenAI 兼容 /chat/completions），照搬 Android 版 LlmTranslate：
/// 每次翻译带上「领域背景 + 前 3 句原文/译文对照」，术语一致、指代不丢。
/// 领域由会话开头文本命中关键词判定。失败返回 nil，由 Translator 兜底。
enum LlmTranslate {
    struct Preset {
        let id: String
        let name: String
        let base: String
        let model: String
        let note: String
    }

    static let presets: [Preset] = [
        Preset(id: "siliconflow", name: "硅基流动",
               base: "https://api.siliconflow.cn/v1", model: "Qwen/Qwen2.5-7B-Instruct",
               note: "国内直连；有免费模型档"),
        Preset(id: "deepseek", name: "DeepSeek",
               base: "https://api.deepseek.com/v1", model: "deepseek-chat",
               note: "国内直连；按量付费，价格很低，质量好"),
        Preset(id: "ark", name: "火山方舟·豆包",
               base: "https://ark.cn-beijing.volces.com/api/v3", model: "",
               note: "模型一栏填方舟的推理接入点 ID（ep- 开头）"),
    ]

    static func preset(id: String) -> Preset {
        presets.first { $0.id == id } ?? presets[0]
    }

    static var effectiveModel: String {
        let m = AppSettings.llmModel.trimmingCharacters(in: .whitespacesAndNewlines)
        return m.isEmpty ? preset(id: AppSettings.llmPreset).model : m
    }

    static var available: Bool {
        !AppSettings.llmKey.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            && !effectiveModel.isEmpty
    }

    // ——— 会话上下文 ———
    private static var history: [(String, String)] = []
    private(set) static var domain: String = "通用"
    private static let lock = NSLock()

    static func resetSession() {
        lock.lock()
        history = []
        domain = "通用"
        lock.unlock()
    }

    static func notePair(src: String, dst: String) {
        if dst.hasPrefix("（") { return } // 翻译失败的占位不进上下文
        lock.lock()
        history.append((src, dst))
        while history.count > 3 { history.removeFirst() }
        lock.unlock()
    }

    /// 领域探测：会话开头文本喂进来，命中关键词即归类（照搬 Android 词表）。
    static func probeDomain(_ text: String) {
        lock.lock()
        if domain == "通用" { domain = detectDomain(text) }
        lock.unlock()
    }

    static func detectDomain(_ text: String) -> String {
        func hit(_ words: [String]) -> Bool { words.contains { text.contains($0) } }
        if hit(["患者", "手术", "临床", "器械", "诊断", "治疗", "医院", "医生", "导管", "支架", "科室", "门诊", "病例"]) { return "医疗健康" }
        if hit(["股票", "营收", "利润", "投资", "股价", "基金", "财报"]) { return "财经" }
        if hit(["合同", "客户", "报价", "订单", "市场", "销售", "渠道", "业绩", "季度", "合作", "经销商"]) { return "商务会议" }
        if hit(["系统", "数据", "接口", "服务器", "软件", "模型", "算法"]) { return "技术" }
        return "通用"
    }

    private static func langName(_ code: String) -> String {
        switch code {
        case "zh": return "中文"
        case "en": return "英文"
        case "ja": return "日文"
        case "ko": return "韩文"
        default: return code
        }
    }

    static func translate(_ text: String, from: String, to: String) async -> String? {
        let key = AppSettings.llmKey.trimmingCharacters(in: .whitespacesAndNewlines)
        let model = effectiveModel
        guard !key.isEmpty, !model.isEmpty else { return nil }
        let p = preset(id: AppSettings.llmPreset)
        guard let url = URL(string: p.base + "/chat/completions") else { return nil }

        lock.lock()
        let ctx = history
        let dom = domain
        lock.unlock()

        let system = "你是专业同声传译员。把用户给出的\(langName(from))文本翻译成\(langName(to))。"
            + "当前领域背景：\(dom)。规则：只输出译文，不要解释、不要加引号；"
            + "术语与前文保持一致；指代要明确；口语译得自然通顺，正式内容保持正式。"
        var messages: [[String: String]] = [["role": "system", "content": system]]
        for (s, d) in ctx {
            messages.append(["role": "user", "content": s])
            messages.append(["role": "assistant", "content": d])
        }
        messages.append(["role": "user", "content": text])

        let body: [String: Any] = ["model": model, "temperature": 0.2, "messages": messages]
        guard let bodyData = try? JSONSerialization.data(withJSONObject: body) else { return nil }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.timeoutInterval = 15
        req.setValue("Bearer \(key)", forHTTPHeaderField: "Authorization")
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = bodyData

        guard let (data, resp) = try? await URLSession.shared.data(for: req),
              (resp as? HTTPURLResponse)?.statusCode == 200,
              let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let choices = root["choices"] as? [[String: Any]],
              let msg = choices.first?["message"] as? [String: Any],
              let content = msg["content"] as? String else { return nil }
        let out = content.trimmingCharacters(in: .whitespacesAndNewlines)
            .trimmingCharacters(in: CharacterSet(charactersIn: "\"「」"))
        return out.isEmpty ? nil : out
    }
}
