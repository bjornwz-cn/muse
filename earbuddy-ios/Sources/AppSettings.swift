import Foundation

/// 全部用户设置（存 UserDefaults，与 Android 版 TranslateStore 对应）。
/// 密钥只存本机 UserDefaults，绝不写进源码。
enum AppSettings {
    private static var d: UserDefaults { UserDefaults.standard }

    /// 翻译服务：llm（默认，大模型首选链）/ microsoft / google / deepl
    static var provider: String {
        get { d.string(forKey: "provider") ?? "llm" }
        set { d.set(newValue, forKey: "provider") }
    }
    static var deeplKey: String {
        get { d.string(forKey: "deepl_key") ?? "" }
        set { d.set(newValue, forKey: "deepl_key") }
    }
    /// 大模型预设 id：siliconflow / deepseek / ark
    static var llmPreset: String {
        get { d.string(forKey: "llm_preset") ?? "siliconflow" }
        set { d.set(newValue, forKey: "llm_preset") }
    }
    static var llmKey: String {
        get { d.string(forKey: "llm_key") ?? "" }
        set { d.set(newValue, forKey: "llm_key") }
    }
    /// 模型覆盖（留空用预设默认；火山方舟预设须填 ep- 接入点 ID）
    static var llmModel: String {
        get { d.string(forKey: "llm_model") ?? "" }
        set { d.set(newValue, forKey: "llm_model") }
    }
    /// 朗读三态（照 Android speak_dest）：auto 总是朗读 / earbuds 仅耳机 / off 不朗读
    static var speakDest: String {
        get { d.string(forKey: "speak_dest") ?? "auto" }
        set { d.set(newValue, forKey: "speak_dest") }
    }
}
