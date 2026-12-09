import Foundation
import AVFoundation

/// 译文朗读（与 Android Speaker 对应）：AVSpeechSynthesizer 队列播报。
final class Speaker {
    static let shared = Speaker()
    private let synth = AVSpeechSynthesizer()

    func say(_ text: String, localeID: String) {
        let u = AVSpeechUtterance(string: text)
        u.voice = AVSpeechSynthesisVoice(language: localeID)
        u.rate = AVSpeechUtteranceDefaultSpeechRate
        synth.speak(u)
    }

    func stop() { synth.stopSpeaking(at: .immediate) }
    var speaking: Bool { synth.isSpeaking }

    /// 当前输出路由是否接了耳机（蓝牙 A2DP/HFP/LE 或有线耳机/耳麦）。
    static func earbudsConnected() -> Bool {
        let earTypes: [AVAudioSession.Port] = [
            .bluetoothA2DP, .bluetoothHFP, .bluetoothLE, .headphones, .headsetMic,
        ]
        return AVAudioSession.sharedInstance().currentRoute.outputs
            .contains { earTypes.contains($0.portType) }
    }

    /// 朗读三态（照 Android speak_dest 的 shouldSpeak）：
    /// auto 总是朗读 / earbuds 仅当前路由有耳机时朗读 / off 不朗读。
    static func shouldSpeak() -> Bool {
        switch AppSettings.speakDest {
        case "off": return false
        case "earbuds": return earbudsConnected()
        default: return true
        }
    }
}
