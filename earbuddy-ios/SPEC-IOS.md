# 耳机助手 iOS 版 — v1.0（iPhone 同传）

结论先行：**iOS 版 = 同传工具**（端上识别 + 大模型翻译 + 字幕/朗读 + 记录）。
**通知播报在 iOS 上做不了**（系统级限制，不是开发量问题），继续由 Android 版承担。

## v1.0 功能范围

| 功能 | 实现 | 说明 |
|---|---|---|
| 实时同传 | ✅ | AVAudioEngine 收音 → SFSpeechRecognizer 端上识别 → 翻译 → 双语字幕 + AVSpeechSynthesizer 朗读 |
| 识别语言 | ✅ | zh-CN / en-US / ja-JP / ko-KR（系统端上识别，优先 requiresOnDeviceRecognition） |
| 语对与方向 | ✅ | 语对三选一：中⇄英 / 中⇄日 / 中⇄韩；方向一键切换。不做自动语向检测（识别器须预先定语言） |
| 翻译链 | ✅ | 与 Android 版同链路：**大模型首选 → 微软（Edge 免费通道）→ 谷歌 gtx 兜底**，首选失败自动换下一通道 |
| 大模型翻译 | ✅ | OpenAI 兼容 /chat/completions；预设同 Android：硅基流动（Qwen/Qwen2.5-7B-Instruct）/ DeepSeek（deepseek-chat）/ 火山方舟（模型填 ep- 接入点 ID）；带前 3 句上下文 + 领域关键词判定（医疗/财经/商务/技术/通用），照搬 LlmTranslate |
| DeepL | ⚠️ 可选 | 设置里选 DeepL 且填 Key 时优先用它，失败回落大模型→微软→谷歌链 |
| 句子聚合 | ✅ | 照 Android 0.9.3：final 碎片先攒，句末标点且 ≥24 字 / 累计 ≥140 字 / 停顿 ≥1.6 秒 任一满足才送翻；停止时冲刷残余 |
| 朗读三态 | ✅ | 照 Android speak_dest：自动=总是朗读 / 仅耳机=当前音频路由含蓝牙（A2DP/HFP/LE）或有线耳机时才朗读 / 关=不朗读。默认自动 |
| 收音来源 | ✅ | 手机麦 / 蓝牙耳机麦（HFP）切换 |
| 翻译记录 | ✅ | 本地 JSON 存储（最近 100 次会话），记录页回看 |
| 设置页 | ✅ | 翻译服务选择、LLM 预设、API Key、模型覆盖、DeepL Key；存 UserDefaults，**源码不含任何密钥** |

## 与 Android 版的差异（平台限制/主动取舍）

| Android 功能 | iOS v1.0 | 原因 |
|---|---|---|
| 通知播报（读其他 App 通知→规则→耳机播报） | ❌ 无 | iOS 不向任何 App 开放读取其他 App 通知的接口；苹果自家「Siri 播报通知」仅支持 AirPods/Beats 且无自定义规则 |
| 云端 ASR（火山流式 / 腾讯 16k_ja 等） | ❌ 不移植 | iOS 系统端上识别已覆盖中英日韩四语，无需云端协议与 Key；代价是识别质量/断句以系统为准 |
| 自动语向检测 | ❌ 无 | SFSpeechRecognizer 须预先指定识别语言；iOS 版用语对 + 方向切换代替 |
| 悬浮窗按钮 | ❌ 无 | iOS 无悬浮窗权限，只能 App 内操作 |
| 会话录音存档 | ❌ v1.0 未做 | 后续版本可加（tap 写文件即可） |
| 保活自检 / 通知门闸 | ❌ 无对象 | 无通知监听可保活 |
| App 内 OTA 更新 | ❌ 无 | iOS 只允许 App Store/TestFlight 更新；个人签名靠回 Xcode 重装 |

## 签名与安装（个人免费签名，王震自签）

前提：Mac 上装好 Xcode（App Store 免费下载），iPhone 与 Mac 同一 Apple ID。

1. 打开工程：`EarBuddyIOS.xcodeproj`（已同步到 Mac 的 muse 文件夹 EarBuddyIOS/ 下，或从 GitHub 仓 muse/earbuddy-ios 取）。
2. Xcode → Settings → Accounts → 用 Apple ID 登录（免费账号即可）。
3. 左侧选 EarBuddyIOS 工程 → Target「EarBuddyIOS」→ Signing & Capabilities：
   - 勾选 Automatically manage signing；
   - Team 选自己的 **Personal Team**（工程未写死团队，CODE_SIGN_STYLE=Automatic）。
4. iPhone 用数据线连 Mac（或同局域网无线调试），在 Xcode 顶部运行设备里选这台 iPhone，点 Run（▶）。
   - iPhone 首次会要求：设置 → 通用 → VPN与设备管理 → 信任该开发者证书；并打开「开发者模式」（设置 → 隐私与安全性 → 开发者模式，iOS 16+ 需要）。
5. 装好后桌面出现「EarBuddyIOS」，首次打开会问麦克风/语音识别权限，允许即可。
6. 进 App 右上角「设置」填大模型 API Key（不填也能用微软/谷歌免费通道）。

**免费签名的限制**：证书 **7 天过期**，过期后 App 打不开，回 Xcode 连 iPhone 重新 Run 一次即可（数据保留）。长期使用可考虑 Apple Developer 账号（$99/年）+ TestFlight（有效期 90 天）或上架。

## 本目录内容

- `Sources/`：SwiftUI 源码（Xcode 16 文件系统同步组，放进文件即自动入工程）：
  - `EarBuddyIOSApp.swift` 入口；`TranslateView.swift` 主界面 + 语对/方向/聚合调度 + 记录页；
  - `SpeechEngine.swift` 端上识别；`SentenceAggregator.swift` 句子聚合；
  - `Translator.swift` 翻译链（微软/谷歌/DeepL）；`LlmTranslate.swift` 大模型翻译；
  - `Speaker.swift` 朗读 + 三态判定；`AppSettings.swift` 设置存储；`SettingsView.swift` 设置页；
  - `Records.swift` 记录存储。
- `EarBuddyIOS.xcodeproj/`：工程文件（bundle id com.bjornwz.earbuddy.ios，iOS 17 起，麦克风/语音识别权限文案已在工程设置里）。
- 本 VM（Linux）无 Xcode，代码未经编译验证；首次构建如有个别报错，按报错行修即可（多为 API 名/签名小问题）。

## 版本

- v1.0（2026-12-09）：语言扩到中英日韩、语对选择、大模型翻译链、句子聚合、朗读三态、设置页。
- 脚手架（2026-11-08）：按 Android v0.3.x 逻辑的初版（仅中英、谷歌/DeepL）。
