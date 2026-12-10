#!/usr/bin/env bash
# 云端/PC 侧调用提醒桥的小工具
#
# 依赖：bash、curl、jq
#
# 环境变量：
#   BRIDGE_URL     服务地址，如 https://rb.example.com
#   AGENT_TOKEN    云端写入口令
#   BRIDGE_DEVICE  设备标识，默认 iphone-bjorn
#
# 用法：
#   ./bridge.sh health
#   ./bridge.sh reminder "向杨旭提交测算表" "2026-12-11T10:00:00+08:00" "截止 10:00" "工作"
#   ./bridge.sh event "与安总过合同" "2026-12-11T13:30:00+08:00" "2026-12-11T14:30:00+08:00" "公司会议室"
#   ./bridge.sh pending
#   ./bridge.sh receipts
#   ./bridge.sh bulk examples/daily-plan.json
#   ./bridge.sh raw reminder.create '{"title":"...","dueAt":"..."}'
#
# 注意：只负责入队，手机同步后才真正写入系统。不要给 1 小时内的事项用本通道
# 安排提醒，来不及同步。

set -euo pipefail

: "${BRIDGE_URL:?请设置 BRIDGE_URL}"
: "${AGENT_TOKEN:?请设置 AGENT_TOKEN}"
DEVICE="${BRIDGE_DEVICE:-iphone-bjorn}"
BASE="${BRIDGE_URL%/}"

new_id() {
  printf 'cmd-%s-%04x%04x' "$(date +%Y%m%d%H%M%S)" "$RANDOM" "$RANDOM"
}

send() {
  local type="$1"
  local payload="$2"
  local id
  id="$(new_id)"
  local body
  body=$(jq -n \
    --arg id "$id" \
    --arg dev "$DEVICE" \
    --arg type "$type" \
    --argjson payload "$payload" \
    '{id:$id, device:$dev, type:$type, payload:$payload, createdAt:(now|todate)}')
  curl -fsS -X POST "$BASE/v1/commands" \
    -H "Authorization: Bearer $AGENT_TOKEN" \
    -H "Content-Type: application/json" \
    -d "$body"
  echo
}

reminder() {
  local title="${1:?标题必填}"
  local due="${2:-}"
  local notes="${3:-}"
  local list="${4:-}"
  local payload
  payload=$(jq -n \
    --arg t "$title" --arg d "$due" --arg n "$notes" --arg l "$list" \
    '{title:$t, alarms:[{minutesBefore:60},{minutesBefore:15}]}
     + (if $d == "" then {} else {dueAt:$d} end)
     + (if $n == "" then {} else {notes:$n} end)
     + (if $l == "" then {} else {listName:$l} end)')
  send "reminder.create" "$payload"
}

event() {
  local title="${1:?标题必填}"
  local start="${2:?开始时间必填}"
  local end="${3:-}"
  local location="${4:-}"
  local calendar="${5:-}"
  local payload
  payload=$(jq -n \
    --arg t "$title" --arg s "$start" --arg e "$end" --arg loc "$location" --arg cal "$calendar" \
    '{title:$t, startAt:$s, alarms:[{minutesBefore:15}]}
     + (if $e == "" then {} else {endAt:$e} end)
     + (if $loc == "" then {} else {location:$loc} end)
     + (if $cal == "" then {} else {calendarName:$cal} end)')
  send "event.create" "$payload"
}

bulk() {
  local file="${1:?需要 JSON 文件}"
  jq -c '.[]' "$file" | while read -r item; do
    local type payload
    type=$(jq -r '.type' <<<"$item")
    payload=$(jq -c '.payload' <<<"$item")
    send "$type" "$payload"
  done
}

cmd="${1:-}"
shift || true
case "$cmd" in
  health)
    curl -fsS "$BASE/health"; echo
    ;;
  reminder)
    reminder "$@"
    ;;
  event)
    event "$@"
    ;;
  raw)
    send "${1:?type}" "${2:?payload json}"
    ;;
  bulk)
    bulk "$@"
    ;;
  pending)
    curl -fsS "$BASE/v1/commands?device=$DEVICE" \
      -H "Authorization: Bearer $AGENT_TOKEN"; echo
    ;;
  receipts)
    curl -fsS "$BASE/v1/receipts?device=$DEVICE" \
      -H "Authorization: Bearer $AGENT_TOKEN"; echo
    ;;
  *)
    sed -n '2,23p' "$0"
    exit 1
    ;;
esac
