import SwiftUI

struct ContentView: View {
    @EnvironmentObject private var store: AppStore
    @Environment(\.scenePhase) private var scenePhase
    @State private var showSettings = false

    var body: some View {
        NavigationStack {
            List {
                Section("状态") {
                    infoRow("服务地址", store.settings.isConfigured ? store.settings.baseURL : "未配置")
                    infoRow("设备标识", store.settings.deviceId.isEmpty ? "未配置" : store.settings.deviceId)
                    infoRow("提醒/日历权限", store.authText)
                    infoRow("最近同步", store.lastSyncText)
                    if let error = store.lastError {
                        Text(error)
                            .font(.footnote)
                            .foregroundStyle(.red)
                    }
                }

                Section {
                    Button {
                        Task { await store.sync(reason: .manual) }
                    } label: {
                        HStack {
                            Label("立即同步", systemImage: "arrow.triangle.2.circlepath")
                            Spacer()
                            if store.isSyncing { ProgressView() }
                        }
                    }
                    .disabled(!store.settings.isConfigured || store.isSyncing)

                    Button {
                        Task { await store.requestAccess() }
                    } label: {
                        Label("申请提醒事项/日历权限", systemImage: "checkmark.shield")
                    }

                    Button {
                        store.createLocalTestReminder()
                    } label: {
                        Label("写一条测试提醒", systemImage: "bell.badge")
                    }
                } footer: {
                    Text("测试提醒直接写入手机，不经过云端，用来确认权限和列表是否正常。")
                }

                Section("最近处理") {
                    if store.results.isEmpty {
                        Text("暂无记录")
                            .foregroundStyle(.secondary)
                    } else {
                        ForEach(store.results) { result in
                            ResultRow(result: result)
                        }
                    }
                }

                Section {
                    Text("后台刷新由系统调度，可能延迟或被推迟。需要更准时，在「快捷指令」里建一个每小时自动化，运行「同步日程到提醒事项」。")
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                }
            }
            .navigationTitle("提醒桥")
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("设置") { showSettings = true }
                }
            }
            .sheet(isPresented: $showSettings) {
                SettingsView()
            }
            .refreshable {
                await store.sync(reason: .manual)
            }
            .onAppear {
                store.refreshAuthStatus()
                store.scheduleBackgroundRefresh()
            }
            .onChange(of: scenePhase) { _, phase in
                if phase == .active {
                    store.refreshAuthStatus()
                    store.scheduleBackgroundRefresh()
                }
            }
            .onOpenURL { url in
                store.handleURL(url)
            }
        }
    }

    private func infoRow(_ title: String, _ value: String) -> some View {
        HStack(alignment: .firstTextBaseline) {
            Text(title)
            Spacer()
            Text(value)
                .font(.footnote)
                .foregroundStyle(.secondary)
                .multilineTextAlignment(.trailing)
        }
    }
}

struct ResultRow: View {
    let result: SyncResult

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(alignment: .firstTextBaseline) {
                Image(systemName: icon)
                    .foregroundStyle(color)
                Text(result.title)
                Spacer()
                Text(result.timeText)
                    .font(.caption2)
                    .foregroundStyle(.secondary)
            }
            Text(result.message)
                .font(.caption)
                .foregroundStyle(.secondary)
        }
        .padding(.vertical, 2)
    }

    private var icon: String {
        switch result.status {
        case .ok: return "checkmark.circle.fill"
        case .failed: return "xmark.octagon.fill"
        case .skipped: return "arrow.uturn.forward.circle.fill"
        }
    }

    private var color: Color {
        switch result.status {
        case .ok: return .green
        case .failed: return .red
        case .skipped: return .orange
        }
    }
}
