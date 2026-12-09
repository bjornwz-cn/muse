import SwiftUI

/// 设置页：翻译服务选择、大模型预设 / API Key / 模型覆盖、DeepL Key。
/// 密钥只存本机 UserDefaults，源码内不含任何密钥。
struct SettingsView: View {
    @State private var provider = AppSettings.provider
    @State private var presetID = AppSettings.llmPreset
    @State private var llmKey = AppSettings.llmKey
    @State private var llmModel = AppSettings.llmModel
    @State private var deeplKey = AppSettings.deeplKey
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            Form {
                Section(header: Text("翻译服务")) {
                    Picker("服务", selection: $provider) {
                        Text("大模型（首选）").tag("llm")
                        Text("微软（免 Key）").tag("microsoft")
                        Text("谷歌（免 Key）").tag("google")
                        Text("DeepL（需 Key）").tag("deepl")
                    }
                    Text("默认走大模型链：大模型 → 微软 → 谷歌，首选失败自动兜底。微软/谷歌为免费通道，免 Key、国内可直连（谷歌可能需代理）。")
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                }

                Section(header: Text("大模型翻译"),
                        footer: Text(LlmTranslate.preset(id: presetID).note)) {
                    Picker("预设", selection: $presetID) {
                        ForEach(LlmTranslate.presets, id: \.id) { p in
                            Text(p.name).tag(p.id)
                        }
                    }
                    SecureField("API Key", text: $llmKey)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                    TextField("模型（留空用预设默认）", text: $llmModel)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                }

                if provider == "deepl" {
                    Section(header: Text("DeepL")) {
                        SecureField("DeepL Key", text: $deeplKey)
                            .textInputAutocapitalization(.never)
                            .autocorrectionDisabled()
                    }
                }

                Section(footer: Text("密钥只存本机（UserDefaults），不上传、不写进源码。")) {
                    EmptyView()
                }
            }
            .navigationTitle("设置")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("完成") { save(); dismiss() }
                }
            }
        }
    }

    private func save() {
        AppSettings.provider = provider
        AppSettings.llmPreset = presetID
        AppSettings.llmKey = llmKey.trimmingCharacters(in: .whitespacesAndNewlines)
        AppSettings.llmModel = llmModel.trimmingCharacters(in: .whitespacesAndNewlines)
        AppSettings.deeplKey = deeplKey.trimmingCharacters(in: .whitespacesAndNewlines)
    }
}
