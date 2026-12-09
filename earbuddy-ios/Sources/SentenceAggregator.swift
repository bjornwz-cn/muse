import Foundation

/// 句子聚合（照 Android 0.9.3 TranslateService 的 feedSentence/flushAgg）：
/// 识别端吐出的 final 碎片先攒成整句再送翻，避免逐碎片翻译不成句。
/// 触发：句末标点且累计 ≥24 字 / 累计 ≥140 字 / 距上一段 ≥1.6 秒停顿（定时器冲刷）。
/// 停止会话时由调用方 drain() 取走残余冲刷。
final class SentenceAggregator {
    var onFlush: ((String) -> Void)?
    /// 缓冲变化回调（参数为当前已攒未翻的文本），供界面显示「攒句中」。
    var onBuffer: ((String) -> Void)?

    private var buffer = ""
    private var lastFeedAt: Date?
    private var timer: Timer?
    private let lock = NSLock()

    func start() {
        stop()
        timer = Timer.scheduledTimer(withTimeInterval: 0.3, repeats: true) { [weak self] _ in
            self?.checkPauseFlush()
        }
    }

    func stop() {
        timer?.invalidate()
        timer = nil
    }

    func feed(_ raw: String) {
        let src = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if src.isEmpty { return }
        lock.lock()
        if !buffer.isEmpty, let prev = buffer.last, let next = src.first,
           Self.needsSpace(prev: prev, next: next) {
            buffer.append(" ")
        }
        buffer += src
        lastFeedAt = Date()
        let endsSentence = buffer.last.map { "。！？!?…".contains($0) } ?? false
        let shouldFlush = (endsSentence && buffer.count >= 24) || buffer.count >= 140
        let snapshot = buffer
        lock.unlock()
        onBuffer?(snapshot)
        if shouldFlush { flush() }
    }

    /// 取走并清空缓冲（不走 onFlush），返回攒着的文本。
    func drain() -> String {
        lock.lock()
        let s = buffer.trimmingCharacters(in: .whitespacesAndNewlines)
        buffer = ""
        lastFeedAt = nil
        lock.unlock()
        return s
    }

    func flush() {
        let s = drain()
        onBuffer?("")
        if !s.isEmpty { onFlush?(s) }
    }

    func reset() {
        _ = drain()
        onBuffer?("")
    }

    private func checkPauseFlush() {
        lock.lock()
        let due = !buffer.isEmpty
            && (lastFeedAt.map { Date().timeIntervalSince($0) >= 1.6 } ?? false)
        lock.unlock()
        if due { flush() }
    }

    /// 与 Android needsSpace 一致：后段以拉丁字母/数字开头、且前段以拉丁字母/数字
    /// 或 .!? 结尾时，拼接处补一个空格（中日韩文本不补）。
    private static func needsSpace(prev: Character, next: Character) -> Bool {
        func latinOrDigit(_ c: Character) -> Bool {
            guard let v = c.asciiValue else { return false }
            return (v >= 65 && v <= 90) || (v >= 97 && v <= 122) || (v >= 48 && v <= 57)
        }
        if !latinOrDigit(next) { return false }
        return latinOrDigit(prev) || prev == "." || prev == "!" || prev == "?"
    }
}
