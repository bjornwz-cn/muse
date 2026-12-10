#!/usr/bin/env bash
# 本地联调脚本：对一个已部署的 reminder-bridge 跑一轮完整协议
#
# 用法：
#   BRIDGE_URL=http://127.0.0.1:8787 AGENT_TOKEN=xxx DEVICE_TOKEN=yyy ./test.sh
#
set -euo pipefail

BASE="${BRIDGE_URL:?请设置 BRIDGE_URL}"
AGENT="${AGENT_TOKEN:?请设置 AGENT_TOKEN}"
DEVICE_TOKEN="${DEVICE_TOKEN:?请设置 DEVICE_TOKEN}"
DEVICE="${BRIDGE_DEVICE:-iphone-bjorn}"
CMD_ID="cmd-test-$(date +%s)-$RANDOM"

echo "== 1. health =="
curl -fsS "$BASE/health"; echo

echo
echo "== 2. agent 入队一条提醒 =="
curl -fsS -X POST "$BASE/v1/commands" \
  -H "Authorization: Bearer $AGENT" \
  -H "Content-Type: application/json" \
  -d @- <<JSON
{
  "id": "$CMD_ID",
  "device": "$DEVICE",
  "type": "reminder.create",
  "payload": {
    "title": "协议联调测试",
    "notes": "由 test.sh 创建",
    "dueAt": "2026-12-11T10:00:00+08:00",
    "alarms": [{"minutesBefore": 15}],
    "listName": "工作"
  }
}
JSON
echo

echo
echo "== 3. 设备视角拉取待执行 =="
curl -fsS "$BASE/v1/commands?device=$DEVICE" \
  -H "Authorization: Bearer $DEVICE_TOKEN"; echo

echo
echo "== 4. 模拟设备回执 =="
curl -fsS -X POST "$BASE/v1/receipts" \
  -H "Authorization: Bearer $DEVICE_TOKEN" \
  -H "Content-Type: application/json" \
  -d @- <<JSON
{
  "device": "$DEVICE",
  "commandId": "$CMD_ID",
  "status": "ok",
  "ekIdentifier": "TEST-EK-ID",
  "executedAt": "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
}
JSON
echo

echo
echo "== 5. 回执后可拉取应为空（该条已执行） =="
curl -fsS "$BASE/v1/commands?device=$DEVICE" \
  -H "Authorization: Bearer $AGENT"; echo

echo
echo "== 6. 读取回执 =="
curl -fsS "$BASE/v1/receipts?device=$DEVICE" \
  -H "Authorization: Bearer $AGENT"; echo

echo
echo "全部请求已跑完。"
