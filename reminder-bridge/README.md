# 提醒桥（Reminder Bridge）

让云端助手把整理好的日程和待办，真正写进 iPhone 自带的「提醒事项」和「日历」。

一句话架构：

```
用户说话 → 云端 AI 解析成结构化指令 → 指令信箱 → iPhone App 拉取 → EventKit 写入 → iOS 到点提醒
```

---

## 1. 能力与边界

| 环节 | 谁负责 | 说明 |
|---|---|---|
| 听懂「明天下午三点提醒我开会」 | 云端 AI | 输出固定结构的 JSON，App 不做自然语言理解 |
| 暂存指令、回收执 | 指令信箱（HTTPS 服务） | 只存结构化数据，不存密钥、不解析语义 |
| 写入系统提醒/日历 | iPhone App | 调 EventKit，必须由 App 进程执行 |
| 到点弹提醒 | iOS 系统 | 写入成功后由系统负责，App 被杀也能响 |

必须说清的三个限制：

1. **云端不能绕过手机直接写 EventKit。** EventKit 只在 App 进程内可用，这是系统沙箱决定的。
2. **同步不是实时的。** App 靠前台打开、后台刷新、快捷指令自动化、深链来拉取；后台刷新由 iOS 调度，可能延迟。**1 小时内要响的提醒，不要只依赖这条通道。**
3. **提醒列表/日历必须已存在，或允许回退默认。** 指定「工作」列表但手机里没有时，App 会写进默认列表，并在回执里说明。

如果你要的是「说完立刻出现在提醒事项里」，需要第二阶段的推送通道（见第 11 节），或者保持 App 在前台。

---

## 2. 架构图

```
┌──────────────┐   ① 结构化成 JSON    ┌──────────────────┐
│  云端 AI      │ ───────────────────▶ │  指令信箱          │
│  （解析、排期）│                      │  POST /v1/commands│
└──────────────┘                      │  GET  /v1/commands│
        ▲                             │  POST /v1/receipts│
        │ ④ 读回执，确认写没写进去       │  GET  /v1/receipts│
        └──────────────────────────── │  （KV / 文件）     │
                                      └────────┬─────────┘
                                               │ ② 拉取待执行
                                               ▼
                                      ┌──────────────────┐
                                      │  iPhone App       │
                                      │  EventKitService  │
                                      │  幂等 + 本地映射   │
                                      └────────┬─────────┘
                                               │ ③ 写入
                                               ▼
                                      ┌──────────────────┐
                                      │ 提醒事项 / 日历    │
                                      │ 到点由 iOS 提醒    │
                                      └──────────────────┘
```

---

## 3. 协议

### 3.1 指令

`POST /v1/commands`（云端令牌）

```json
{
  "id": "cmd-20261210-0001",
  "device": "iphone-bjorn",
  "type": "reminder.create",
  "createdAt": "2026-12-10T21:40:00+08:00",
  "payload": {
    "title": "向杨旭提交测算表",
    "notes": "截止 12-11 10:00",
    "dueAt": "2026-12-11T10:00:00+08:00",
    "alarms": [{ "minutesBefore": 60 }, { "minutesBefore": 15 }],
    "listName": "工作"
  }
}
```

- `id`：调用方生成，6–96 位，只允许字母数字和 `_.:-`。**同一 id 重复提交只入队一次**，是幂等键。
- `device`：设备标识，3–64 位字母数字和 `_-`。多台手机用不同标识。
- `type`：`reminder.create|update|delete`、`event.create|update|delete`。
- `createdAt`：可选，缺省用服务端时间。决定同一设备内的执行顺序；同一秒入队的多条不保证严格先后。

`payload` 字段：

| 字段 | 类型 | 用于 | 说明 |
|---|---|---|---|
| `title` | string | 全部 create/update | 必填（create），≤200 字 |
| `notes` | string | 全部 | ≤5000 字 |
| `dueAt` | ISO8601 / `YYYY-MM-DD` | 提醒 | 到期时间；全天提醒只传日期并设 `isAllDay:true` |
| `startAt` | ISO8601 | 日程 | create 必填 |
| `endAt` | ISO8601 | 日程 | 缺省 = 开始 + 1 小时 |
| `isAllDay` | bool | 提醒/日程 | 全天 |
| `alarms` | array | 全部 | `minutesBefore` 提前分钟；或 `at` 绝对时间 |
| `listName` | string | 提醒 | 目标列表名，找不到回退默认列表 |
| `calendarName` | string | 日程 | 目标日历名，找不到回退默认日历 |
| `location` | string | 日程 | 地点 |
| `targetId` | string | update/delete | 上一条回执里的 `ekIdentifier` |

时间一律带时区偏移（`+08:00`），服务端只做格式校验，不做时区换算。`YYYY-MM-DD` 按手机本地时区解释。

### 3.2 回执

App 执行完一条指令后回写：

```json
{
  "device": "iphone-bjorn",
  "commandId": "cmd-20261210-0001",
  "status": "ok",
  "ekIdentifier": "x-coredata://.../EKReminder/p123",
  "error": null,
  "executedAt": "2026-12-10T21:42:11+08:00"
}
```

- `status`：`ok`（已写入）、`failed`（失败，`error` 给原因）、`skipped`（本地判定已处理，避免重复）。
- `ekIdentifier`：EventKit 的稳定标识，**更新和删除必须用它作为 `targetId`**。
- 收到回执后，服务端把指令状态从 `pending` 改为 `done|failed|skipped`，不再下发。

### 3.3 状态流转

```
pending ──App 执行成功──▶ done
   │
   ├──App 执行失败──▶ failed
   ├──本地已处理──▶ skipped
   └──30 天未处理──▶ 过期清理
```

App 侧还有第二层幂等：本地记录「指令 id → ekIdentifier」，重复下发直接回 `skipped`。所以「回执发送失败、下次再拉」不会写出两条。

### 3.4 接口清单

| 方法 | 路径 | 令牌 | 说明 |
|---|---|---|---|
| GET | `/health` | 无 | 探活 |
| POST | `/v1/commands` | agent | 入队 |
| GET | `/v1/commands?device=&limit=&status=all` | agent 或 device | 拉取，默认只返回 `pending` |
| POST | `/v1/receipts` | agent 或 device | 回执 |
| GET | `/v1/receipts?device=&since=&limit=` | agent 或 device | 查回执 |

---

## 4. 目录

```
ios-reminder-bridge/
├── README.md                  # 本文件
├── server/
│   ├── worker.js              # Cloudflare Worker 版指令信箱
│   ├── wrangler.toml          # Worker 配置
│   ├── node-server.js         # 零依赖 Node 版（自有服务器/NAS）
│   └── test.sh                # 协议联调脚本
├── ios/
│   ├── project.yml            # XcodeGen 工程描述
│   └── ReminderBridge/
│       ├── ReminderBridgeApp.swift
│       ├── ContentView.swift
│       ├── SettingsView.swift
│       ├── AppStore.swift
│       ├── EventKitService.swift
│       ├── APIClient.swift
│       ├── Models.swift
│       ├── BridgeSettings.swift
│       ├── ProcessedStore.swift
│       ├── DateParser.swift
│       ├── AppIntents.swift
│       └── Info.plist
├── tools/
│   └── bridge.sh              # 云端/PC 侧调用脚本
└── examples/
    ├── daily-plan.json        # 批量入队示例
    └── update-reminder.json   # 修改示例
```

---

## 5. 部署指令信箱

两个实现，接口完全一致，选一个即可。

### 5.1 Cloudflare Worker + KV（推荐，免运维）

```bash
cd server
npm install -g wrangler        # 或 npx wrangler
wrangler login

# 1) 建 KV
wrangler kv namespace create REMINDER_KV
# 把输出里的 id 填进 wrangler.toml

# 2) 配两个口令（自己生成，不要复用别的密码）
openssl rand -hex 24           # 当作 AGENT_TOKEN
openssl rand -hex 24           # 当作 DEVICE_TOKEN
wrangler secret put AGENT_TOKEN
wrangler secret put DEVICE_TOKEN

# 3) 部署
wrangler deploy
```

然后给 Worker 绑一个自己的域名（`rb.example.com`），或直接用 `*.workers.dev`。**生产环境必须 HTTPS。**

### 5.2 Node 单文件（自有服务器 / NAS / 内网穿透）

要求 Node 18+，零第三方依赖：

```bash
cd server
AGENT_TOKEN="$(openssl rand -hex 24)" \
DEVICE_TOKEN="$(openssl rand -hex 24)" \
PORT=8787 DATA_DIR=./data \
node node-server.js
```

用 nginx/Caddy 反代到 443 并配证书。数据就是 `DATA_DIR` 下的 JSON 文件，直接打包备份即可；30 天自动清理。

启动后先跑一遍联调：

```bash
BRIDGE_URL=http://127.0.0.1:8787 \
AGENT_TOKEN=<agent 口令> \
DEVICE_TOKEN=<device 口令> \
./server/test.sh
```

脚本会依次验证：探活 → 入队 → 设备拉取 → 回执 → 确认不再下发 → 读回执。

### 5.3 最小生产要求

- 只开 HTTPS，HTTP 仅限本机调试；
- 两个口令分开：云端口令能写指令，设备口令不能写指令；
- 服务端不存任何日历内容之外的隐私数据，30 天过期；
- 定期备份 KV/数据目录；
- 设备丢失时轮换 `DEVICE_TOKEN` 并在 App 里重新配置。

---

## 6. iOS App

### 6.1 环境

- macOS + Xcode 15 以上；
- 真机 iOS 17 以上（EventKit 全量权限接口从 17 开始）；
- Apple ID（免费账号可自签，7 天需重签；付费开发者账号 1 年，可走 TestFlight）。

### 6.2 用 XcodeGen 生成工程

```bash
brew install xcodegen
cd ios
# 先改 project.yml 里的 PRODUCT_BUNDLE_IDENTIFIER 和 DEVELOPMENT_TEAM
xcodegen generate
open ReminderBridge.xcodeproj
```

### 6.3 手动建工程时对应的设置

如果不用 XcodeGen，在 Xcode 里新建 iOS App（SwiftUI），然后：

1. 把 `ios/ReminderBridge/*.swift` 拖进 target；
2. 用 `ios/ReminderBridge/Info.plist` 替换自动生成的 Info.plist，或在 Build Settings 里把 `GENERATE_INFOPLIST_FILE` 设为 `NO`、`INFOPLIST_FILE` 指向它；
3. Signing & Capabilities 选自己的 Team；
4. 确认 `Background Modes` 勾了 `Background fetch`（Info.plist 里已有 `UIBackgroundModes`）；
5. 确认 `BGTaskSchedulerPermittedIdentifiers` 里的值与 `AppStore.backgroundTaskId` 一致。

> 改了 Bundle ID 时，后台任务标识 `com.bjorn.reminderbridge.sync` 可以保留，但 Info.plist 与代码里必须完全一致。

### 6.4 权限与 Info.plist 关键键

| 键 | 作用 |
|---|---|
| `NSRemindersFullAccessUsageDescription` | iOS 17+ 提醒事项全量访问 |
| `NSRemindersUsageDescription` | iOS 16 兼容 |
| `NSCalendarsFullAccessUsageDescription` | iOS 17+ 日历全量访问 |
| `NSCalendarsUsageDescription` | iOS 16 兼容 |
| `UIBackgroundModes = fetch` | 后台刷新 |
| `BGTaskSchedulerPermittedIdentifiers` | 后台任务标识 |
| `CFBundleURLTypes` | `reminderbridge://` 深链 |

首次进入点「申请提醒事项/日历权限」，两个系统弹窗都要允许。之后可在 `设置 > 隐私与安全性 > 提醒事项/日历` 里检查。

### 6.5 首次配置

打开 App → 设置，填三项：

- 服务地址：`https://rb.example.com`
- 设备标识：`iphone-bjorn`（与云端指令里的 `device` 一致）
- 设备令牌：部署时生成的 `DEVICE_TOKEN`

点「测试连接」应返回「连接正常」。也可以把三项拼成一条深链，在手机上点开一次：

```
reminderbridge://setup?url=https%3A%2F%2Frb.example.com&device=iphone-bjorn&token=<DEVICE_TOKEN>
```

链接里含令牌，只在自己设备上用，用完不要转发。

### 6.6 安装

- 自用：Xcode 直连手机运行（免费账号 7 天有效，到期重签）；
- 长期：付费开发者账号 + TestFlight（90 天一轮）或 Ad Hoc；
- 不需要上架 App Store。EventKit 权限和 App Intent 都不要求上架。

---

## 7. 联调顺序

1. 启动服务端，跑 `server/test.sh` 全绿；
2. 手机装好 App，配置三项，点「测试连接」；
3. 点「写一条测试提醒」——应在 5 分钟后收到本地提醒，说明权限和列表正常；
4. 云端入队一条（用 `tools/bridge.sh reminder ...`）；
5. 手机点「立即同步」——「提醒事项」里应出现该条，App 的「最近处理」显示成功，并带上写入的列表名；
6. 云端 `./tools/bridge.sh receipts` 应能读到 `ekIdentifier`；
7. 用该 `ekIdentifier` 发一条 `reminder.update`，手机同步后确认时间被改；
8. 再发 `reminder.delete`，确认事项消失；
9. 把 App 退到后台，等系统调度或手动触发 Shortcuts 自动化，确认无前台也能同步。

---

## 8. 云端怎么调用

部署完成后，把 `BRIDGE_URL` 和 `AGENT_TOKEN` 交给云端助手，存到工作目录的本地配置里（不要写进代码仓库）。之后可以直接：

```bash
export BRIDGE_URL=https://rb.example.com
export AGENT_TOKEN=<agent 口令>
export BRIDGE_DEVICE=iphone-bjorn

./tools/bridge.sh reminder "向杨旭提交测算表" "2026-12-11T10:00:00+08:00" "截止 10:00" "工作"
./tools/bridge.sh event "与安总过合同" "2026-12-11T13:30:00+08:00" "2026-12-11T14:30:00+08:00" "公司会议室"
./tools/bridge.sh bulk examples/daily-plan.json
./tools/bridge.sh pending
./tools/bridge.sh receipts
```

约定：

- **提前量**：提醒默认提前 60 分钟和 15 分钟各响一次，日程默认提前 15 分钟；用户明确说「提前半小时」就只传 30。
- **时间**：一律用 `+08:00` 的 ISO 时间；全天事项只传日期并 `isAllDay:true`。
- **粒度**：一条会议一个 `event.create`；一条要跟进的事一个 `reminder.create`，不把整份计划塞进一条备注。
- **时效**：距开始不足 1 小时的，不要只排进这条通道；同时用会话消息或设备亮灯提醒本人。
- **回执**：入队只是「已排入」，必须看到 `receipts` 里 `ok` 才能说「已经写进手机」。

---

## 9. iOS 的可靠性：四种触发方式

按可靠性从高到低：

1. **快捷指令自动化（推荐兜底）**
   「快捷指令」App → 自动化 → 时间触发 → 每小时 → 运行「同步日程到提醒事项」（App 已内置该 Intent）→ 关闭「运行前询问」。
   这是目前在后台最稳定的定时触发方式。
2. **打开 App / 下拉刷新**：一定会同步，适合用户主动查看时。
3. **后台 App 刷新**：App 注册了 `BGAppRefreshTask`，最早 15 分钟一次，但 iOS 按使用习惯调度，可能延后数小时。
4. **深链 / Siri**：`reminderbridge://sync`，或说「用提醒桥同步日程」。

系统在**写入成功之后**才接管提醒；也就是说，只要在到期前完成同步，提醒本身是准的。风险只在「写入太晚」。

---

## 10. 安全

- 两个令牌职责分离：`AGENT_TOKEN` 能写指令，`DEVICE_TOKEN` 只能读本设备指令、写回执。
- 设备令牌泄露的后果是：能看到待写入的日程内容、能伪造回执；不能向手机写任意内容。发现泄露立即轮换。
- 服务端只接受校验过的结构，标题/备注有长度上限，指令 30 天过期。
- App 端令牌存在本地 `UserDefaults`；要更严可以换成 Keychain（改动集中在 `BridgeSettings.swift`）。
- 不要用聊天工具明文长期传 `AGENT_TOKEN`；配置一次后存到本机受控位置。

---

## 11. 演进路线

### 第一阶段（本仓库，已完成）

轮询式写入 + 回执 + 幂等 + 快捷指令兜底。

### 第二阶段：近实时推送

1. App 开启 Push Notifications，把 APNs device token 上报到服务端（新增 `POST /v1/devices`）；
2. 云端入队后，服务端向该设备发静默推送（`content-available: 1`，优先级 5）；
3. App 在 `application(_:didReceiveRemoteNotification:fetchCompletionHandler:)` 里触发一次同步；
4. App 被用户强杀时静默推送不保证到达，仍需保留轮询和快捷指令。

服务端签名 APNs 需要 `.p8` 密钥和 JWT（ES256），放在 Worker secret 或服务器环境变量里，不进仓库。

### 第三阶段：交互增强

- 插入前在 App 内做「待确认」列表，用户点一下才写（适合对外会议）；
- 写入后把 `ekIdentifier` 反查展示，支持在 App 内撤销；
- 和硬件屏幕联动：同步完成后显示「今日 3 场会，已写入」；
- 多设备：同一 `device` 只允许一台手机消费，换机时改标识。

---

## 12. 排障

| 现象 | 排查 |
|---|---|
| 点同步报 401 | 设备令牌与服务端 `DEVICE_TOKEN` 不一致 |
| 点同步报 404 | `BRIDGE_URL` 多了/少了路径，或服务未部署到该域名 |
| 指令一直 pending | App 没同步：检查设置三项、网络、是否允许后台刷新 |
| 回执 failed：没有权限 | 到系统设置里给 App 开提醒事项/日历权限 |
| 提醒没出现在指定列表 | 列表名不一致，已回退默认列表；看回执的 summary |
| 出现两条一样 | 云端用了不同 `id` 重复入队；同一件事必须复用同一 id |
| 更新/删除失败 notFound | `targetId` 用了旧标识或事项已被手动删除 |
| 时间差 8 小时 | 传了不带时区的时间；统一用 `+08:00` |
| 免费账号 7 天后打不开 | 重签；长期用付费账号 + TestFlight |

---

## 13. 已知限制

- EventKit 的提醒没有子任务；清单类内容只能放备注，或用多条提醒表达。
- 全天提醒的时间语义由系统决定，跨时区旅行时以手机本地日期为准。
- iOS 不保证后台执行，本方案用「轮询 + 快捷指令 + 可选推送」组合降低延迟，不承诺秒级。
- 删除是物理删除，不进「最近删除」；需要可恢复就不要用 delete，改用 update 改标题标记。
- 本仓库的 Swift 代码未在无 Xcode 的环境中编译验证；协议层已用 Node 实测通过。

---

## 14. 验收清单

- [ ] 服务端 `/health` 正常，`test.sh` 六步全过
- [ ] App 能授权提醒事项与日历
- [ ] 本地测试提醒 5 分钟后响
- [ ] 云端入队 → 手机同步 → 提醒事项出现
- [ ] 回执 `ok` 且带 `ekIdentifier`
- [ ] 重复入队不产生两条
- [ ] update 改时间生效
- [ ] delete 删除生效
- [ ] 快捷指令「每小时」自动化可后台触发
- [ ] 关掉 App 后仍能收到已写入的提醒
