import SwiftUI

struct SettingsView: View {
    @EnvironmentObject private var store: AppStore
    @Environment(\.dismiss) private var dismiss
    @State private var draft = BridgeSettings.load()
    @State private var testMessage: String?
    @State private var testing = false

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("https://rb.example.com", text: $draft.baseURL)
                        .textInputAutocapitalization(.never)
                        .keyboardType(.URL)
                        .autocorrectionDisabled()
                    TextField("设备标识（如 iphone-bjorn）", text: $draft.deviceId)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                    SecureField("设备令牌", text: $draft.token)
                } header: {
                    Text("服务")
                } footer: {
                    Text("三项都由云端生成。设备令牌只允许读取本设备指令和回写回执，不能创建指令。")
                }

                Section {
                    Button("保存") {
                        store.saveSettings(draft)
                        dismiss()
                    }

                    Button {
                        testing = true
                        testMessage = nil
                        Task {
                            testMessage = await store.checkHealth(draft)
                            testing = false
                        }
                    } label: {
                        HStack {
                            Text("测试连接")
                            Spacer()
                            if testing { ProgressView() }
                        }
                    }
                    .disabled(testing)
                }

                if let testMessage {
                    Section {
                        Text(testMessage)
                            .font(.footnote)
                            .foregroundStyle(testMessage == "连接正常" ? .green : .red)
                    }
                }

                Section("首次配置的另一种方式") {
                    Text("用已配置好的手机打开：reminderbridge://setup?url=…&device=…&token=…，可一次写入三项并立即同步。链接含令牌，只在自己设备上使用一次。")
                        .font(.footnote)
                }
            }
            .navigationTitle("设置")
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("关闭") { dismiss() }
                }
            }
            .onAppear {
                draft = store.settings
            }
        }
    }
}
