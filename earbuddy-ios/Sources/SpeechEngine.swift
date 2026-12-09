import Foundation
import Speech
import AVFoundation

/// 实时语音识别：AVAudioEngine 收音 → SFSpeechRecognizer 流式识别。
/// 优先端上识别（requiresOnDeviceRecognition）。支持 zh-CN / en-US / ja-JP / ko-KR，
/// 与 Android 版的语言范围对齐（云端 ASR 不移植，iOS 侧全部走系统端上识别）。
/// partial 实时回显、final 交给 SentenceAggregator 攒句后翻译。
final class SpeechEngine: NSObject {
    var onPartial: ((String) -> Void)?
    var onFinal: ((String) -> Void)?
    var onLevel: ((Float) -> Void)?
    var onError: ((String) -> Void)?

    private let audioEngine = AVAudioEngine()
    private var recognizer: SFSpeechRecognizer?
    private var request: SFSpeechAudioBufferRecognitionRequest?
    private var task: SFSpeechRecognitionTask?
    private(set) var running = false

    static func requestPermissions(_ done: @escaping (Bool) -> Void) {
        SFSpeechRecognizer.requestAuthorization { s1 in
            AVAudioSession.sharedInstance().requestRecordPermission { s2 in
                DispatchQueue.main.async { done(s1 == .authorized && s2) }
            }
        }
    }

    /// useBtMic=true 时优先蓝牙 HFP 麦克风（耳机麦），否则手机麦。
    func start(localeID: String, useBtMic: Bool) {
        stop()
        let locale = Locale(identifier: localeID)
        guard let rec = SFSpeechRecognizer(locale: locale), rec.isAvailable else {
            onError?("识别器不可用（\(localeID)）"); return
        }
        recognizer = rec

        let session = AVAudioSession.sharedInstance()
        do {
            var options: AVAudioSession.CategoryOptions = [.duckOthers]
            if useBtMic { options.insert(.allowBluetooth) }
            try session.setCategory(.playAndRecord, mode: .measurement, options: options)
            try session.setActive(true, options: .notifyOthersOnDeactivation)
            if useBtMic, let bt = session.availableInputs?.first(where: { $0.portType == .bluetoothHFP }) {
                try session.setPreferredInput(bt)
            }
        } catch { onError?("音频会话失败：\(error.localizedDescription)"); return }

        let input = audioEngine.inputNode
        let format = input.outputFormat(forBus: 0)
        input.removeTap(onBus: 0)
        input.installTap(onBus: 0, bufferSize: 1024, format: format, block: tapBlock())
        audioEngine.prepare()
        do { try audioEngine.start() } catch {
            onError?("录音启动失败：\(error.localizedDescription)"); return
        }
        running = true
        beginTask(localeID: localeID)
    }

    /// tap 回调：把音频喂给当前识别请求，并算简易电平（通道均方根）。
    private func tapBlock() -> (AVAudioPCMBuffer, AVAudioTime) -> Void {
        return { [weak self] buffer, _ in
            guard let self else { return }
            self.request?.append(buffer)
            if let data = buffer.floatChannelData?[0] {
                let n = Int(buffer.frameLength)
                var sum: Float = 0
                for i in 0..<n { sum += data[i] * data[i] }
                let rms = n > 0 ? sqrt(sum / Float(n)) : 0
                DispatchQueue.main.async { self.onLevel?(min(1, rms * 6)) }
            }
        }
    }

    private func beginTask(localeID: String) {
        guard let rec = recognizer else { return }
        let req = SFSpeechAudioBufferRecognitionRequest()
        req.shouldReportPartialResults = true
        if rec.supportsOnDeviceRecognition { req.requiresOnDeviceRecognition = true }
        request = req
        task = rec.recognitionTask(with: req) { [weak self] result, error in
            guard let self else { return }
            if let result {
                let text = result.bestTranscription.formattedString
                if result.isFinal {
                    if !text.isEmpty { self.onFinal?(text) }
                    // 一段结束后自动续上下一段（tap 闭包读 self.request，已指向新请求）
                    if self.running { self.beginTask(localeID: localeID) }
                } else {
                    self.onPartial?(text)
                }
            }
            if let error, self.running {
                self.onError?("识别中断：\(error.localizedDescription)")
                self.stop()
            }
        }
    }

    func stop() {
        running = false
        if audioEngine.isRunning {
            audioEngine.stop()
            audioEngine.inputNode.removeTap(onBus: 0)
        }
        request?.endAudio()
        task?.cancel()
        request = nil; task = nil
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
    }
}
