import SwiftUI

/// 语言（短码与 Android 版一致：zh/en/ja/ko）。
enum Lang: String, CaseIterable {
    case zh, en, ja, ko

    var code: String { rawValue }
    var localeID: String {
        switch self {
        case .zh: return "zh-CN"
        case .en: return "en-US"
        case .ja: return "ja-JP"
        case .ko: return "ko-KR"
        }
    }
    var displayName: String {
        switch self {
        case .zh: return "中文"
        case .en: return "英文"
        case .ja: return "日文"
        case .ko: return "韩文"
        }
    }
}

/// 同传主界面（与 Android TranslateActivity 对应）：语对选择 + 方向切换、双语字幕、
/// 收音来源（手机麦/耳机麦）、朗读三态、句子聚合、会话结束自动存记录。
struct TranslateView: View {
    @StateObject private var vm = TranslateVM()
    @State private var showRecords = false
    @State private var showSettings = false

    var body: some View {
        NavigationStack {
            VStack(spacing: 12) {
                HStack {
                    Picker("语对", selection: $vm.pairIndex) {
                        ForEach(0..<TranslateVM.pairLabels.count, id: \.self) { i in
                            Text(TranslateVM.pairLabels[i]).tag(i)
                        }
                    }
                    .pickerStyle(.menu)
                    .disabled(vm.running)
                    Spacer()
                    Button("记录") { showRecords = true }
                    Button("设置") { showSettings = true }
                }
                .font(.subheadline)

                HStack {
                    Button(vm.directionLabel) { vm.toggleDirection() }
                        .disabled(vm.running)
                    Spacer()
                    Toggle("耳机麦", isOn: $vm.useBtMic)
                        .disabled(vm.running)
                        .fixedSize()
                }
                .font(.subheadline)

                HStack(spacing: 8) {
                    Text("朗读").font(.subheadline)
                    Picker("朗读", selection: $vm.speakDest) {
                        Text("自动").tag("auto")
                        Text("仅耳机").tag("earbuds")
                        Text("关").tag("off")
                    }
                    .pickerStyle(.segmented)
                }

                // 收音电平条
                ProgressView(value: vm.level)
                    .progressViewStyle(.linear)
                    .animation(.linear(duration: 0.1), value: vm.level)

                Text(vm.status).font(.footnote).foregroundStyle(.secondary)
                    .frame(maxWidth: .infinity, alignment: .leading)

                ScrollViewReader { proxy in
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: 10) {
                            ForEach(vm.lines) { line in
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(line.src)
                                    Text(line.dst).foregroundStyle(.blue)
                                }
                                .id(line.id)
                            }
                            if !vm.pending.isEmpty {
                                Text(vm.pending).foregroundStyle(.orange)
                            }
                            if !vm.partial.isEmpty {
                                Text(vm.partial).foregroundStyle(.secondary)
                            }
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .onChange(of: vm.lines.count) {
                        if let last = vm.lines.last { proxy.scrollTo(last.id, anchor: .bottom) }
                    }
                }

                Button(vm.running ? "停止翻译" : "开始翻译") {
                    vm.toggle()
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.large)
            }
            .padding()
            .navigationTitle("耳机助手 · 同传")
            .navigationBarTitleDisplayMode(.inline)
            .sheet(isPresented: $showRecords) { RecordsView() }
            .sheet(isPresented: $showSettings) { SettingsView() }
        }
    }
}

@MainActor
final class TranslateVM: ObservableObject {
    static let pairs: [(Lang, Lang)] = [(.zh, .en), (.zh, .ja), (.zh, .ko)]
    static let pairLabels = ["中⇄英", "中⇄日", "中⇄韩"]

    @Published var running = false
    @Published var pairIndex: Int = UserDefaults.standard.integer(forKey: "pair_index") {
        didSet { UserDefaults.standard.set(pairIndex, forKey: "pair_index") }
    }
    @Published var reversed: Bool = UserDefaults.standard.bool(forKey: "pair_reversed") {
        didSet { UserDefaults.standard.set(reversed, forKey: "pair_reversed") }
    }
    @Published var useBtMic = false
    @Published var speakDest: String = AppSettings.speakDest {
        didSet { AppSettings.speakDest = speakDest }
    }
    @Published var level: Float = 0
    @Published var status = "点「开始翻译」，对着麦克风说话即可（识别在本机进行）"
    @Published var partial = ""
    /// 已攒未翻的句子（聚合缓冲），橙色显示
    @Published var pending = ""
    @Published var lines: [SubtitleLine] = []

    private let engine = SpeechEngine()
    private let aggregator = SentenceAggregator()
    private var sessionStart: Date?
    /// 领域探测素材：会话开头约 300 字内喂给 LlmTranslate 判定领域
    private var domainProbe = ""

    var from: Lang { let p = Self.pairs[pairIndex]; return reversed ? p.1 : p.0 }
    var to: Lang { let p = Self.pairs[pairIndex]; return reversed ? p.0 : p.1 }

    var directionLabel: String {
        "\(from.displayName) → \(to.displayName)（点击切换）"
    }

    func toggleDirection() { reversed.toggle() }

    func toggle() { running ? stop() : start() }

    func start() {
        SpeechEngine.requestPermissions { [weak self] ok in
            guard let self else { return }
            guard ok else { self.status = "❌ 请在系统设置里允许麦克风与语音识别权限"; return }
            self.lines = []
            self.partial = ""
            self.pending = ""
            self.domainProbe = ""
            self.sessionStart = Date()
            LlmTranslate.resetSession()
            self.aggregator.reset()
            self.aggregator.onFlush = { [weak self] text in
                guard let self else { return }
                Task { await self.translateAndAppend(text) }
            }
            self.aggregator.onBuffer = { [weak self] buf in self?.pending = buf }
            self.aggregator.start()
            self.engine.onPartial = { [weak self] t in self?.partial = t }
            self.engine.onLevel = { [weak self] v in self?.level = v }
            self.engine.onError = { [weak self] m in self?.status = "❌ \(m)" }
            self.engine.onFinal = { [weak self] text in
                guard let self else { return }
                self.partial = ""
                self.aggregator.feed(text)
            }
            self.engine.start(localeID: self.from.localeID, useBtMic: self.useBtMic)
            self.running = true
            self.status = "识别中…（攒够整句自动翻译，停顿 1.6 秒也会送翻）"
        }
    }

    private func translateAndAppend(_ text: String) async {
        if domainProbe.count <= 300 {
            domainProbe += text
            LlmTranslate.probeDomain(domainProbe)
        }
        do {
            let dst = try await Translator.translate(text, from: from.code, to: to.code)
            lines.append(SubtitleLine(src: text, dst: dst, time: Date()))
            if Speaker.shouldSpeak() { Speaker.shared.say(dst, localeID: to.localeID) }
        } catch {
            lines.append(SubtitleLine(src: text, dst: "（翻译失败：\(error.localizedDescription)）", time: Date()))
        }
    }

    func stop() {
        engine.stop()
        aggregator.stop()
        running = false
        level = 0
        partial = ""
        Speaker.shared.stop()
        status = "已停止"
        // 冲刷聚合残余：翻完再存记录，避免最后一句丢失
        let rest = aggregator.drain()
        pending = ""
        if !rest.isEmpty {
            Task {
                await self.translateAndAppend(rest)
                self.saveRecord()
            }
        } else {
            saveRecord()
        }
    }

    private func saveRecord() {
        if let start = sessionStart, !lines.isEmpty {
            RecordStore.append(record: SessionRecord(startedAt: start, lines: lines))
        }
        sessionStart = nil
    }
}

struct RecordsView: View {
    @State private var records = RecordStore.load()
    var body: some View {
        NavigationStack {
            List(records) { rec in
                Section(header: Text(rec.startedAt, style: .date)) {
                    ForEach(rec.lines) { line in
                        VStack(alignment: .leading, spacing: 2) {
                            Text(line.src)
                            Text(line.dst).foregroundStyle(.blue)
                        }
                    }
                }
            }
            .navigationTitle("翻译记录")
            .navigationBarTitleDisplayMode(.inline)
        }
    }
}
