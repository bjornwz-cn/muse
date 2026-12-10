#!/usr/bin/env node
'use strict';

/**
 * Reminder Bridge — 云端指令信箱（零依赖 Node 实现）
 *
 * 用途：云端助手把结构化日程/提醒 POST 进来，iOS App 拉取后写入系统
 * 提醒事项/日历，再回写回执。
 *
 * 环境变量：
 *   AGENT_TOKEN   云端写入指令/读取回执的口令（必填）
 *   DEVICE_TOKEN  iOS App 读取指令/写回执的口令（必填）
 *   PORT          端口，默认 8787
 *   DATA_DIR      数据目录，默认 ./data
 *   HOST          监听地址，默认 0.0.0.0
 *
 * 只依赖 Node 18+ 内置模块。放公网时必须置于 HTTPS 之后。
 */

const http = require('http');
const fs = require('fs');
const path = require('path');

const PORT = Number(process.env.PORT || 8787);
const HOST = process.env.HOST || '0.0.0.0';
const DATA_DIR = process.env.DATA_DIR || path.join(__dirname, 'data');
const AGENT_TOKEN = process.env.AGENT_TOKEN || '';
const DEVICE_TOKEN = process.env.DEVICE_TOKEN || '';
const TTL_MS = 30 * 24 * 60 * 60 * 1000;
const MAX_BODY = 32 * 1024;

if (!AGENT_TOKEN || !DEVICE_TOKEN) {
  console.error('缺少 AGENT_TOKEN / DEVICE_TOKEN 环境变量');
  process.exit(1);
}

for (const d of ['cmd', 'idx', 'rcpt']) {
  fs.mkdirSync(path.join(DATA_DIR, d), { recursive: true });
}

const TYPES = new Set([
  'reminder.create', 'reminder.update', 'reminder.delete',
  'event.create', 'event.update', 'event.delete',
]);

function send(res, status, body) {
  const data = JSON.stringify(body);
  res.writeHead(status, {
    'content-type': 'application/json; charset=utf-8',
    'cache-control': 'no-store',
  });
  res.end(data);
}

function safeEqual(a, b) {
  if (typeof a !== 'string' || typeof b !== 'string' || a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

function bearer(req) {
  const h = req.headers.authorization || '';
  return h.startsWith('Bearer ') ? h.slice(7).trim() : '';
}

function isAgent(req) { return safeEqual(bearer(req), AGENT_TOKEN); }
function isDevice(req) { return safeEqual(bearer(req), DEVICE_TOKEN); }
function isAny(req) { return isAgent(req) || isDevice(req); }

const isIso = (s) => typeof s === 'string' && s.length >= 10 && !Number.isNaN(Date.parse(s));
const validDevice = (s) => typeof s === 'string' && /^[A-Za-z0-9_-]{3,64}$/.test(s);
const validId = (s) => typeof s === 'string' && /^[A-Za-z0-9_.:-]{6,96}$/.test(s);

function validatePayload(type, p) {
  if (!p || typeof p !== 'object' || Array.isArray(p)) return 'invalid_payload';
  if (typeof p.title === 'string' && p.title.length > 200) return 'title_too_long';
  if (typeof p.notes === 'string' && p.notes.length > 5000) return 'notes_too_long';
  if (type.endsWith('.update') || type.endsWith('.delete')) {
    if (typeof p.targetId !== 'string' || !p.targetId) return 'missing_targetId';
  }
  if (type.endsWith('.create') && !(typeof p.title === 'string' && p.title.trim())) {
    return 'missing_title';
  }
  if (p.dueAt && !isIso(p.dueAt)) return 'invalid_dueAt';
  if (type.startsWith('event.')) {
    if (p.startAt && !isIso(p.startAt)) return 'invalid_startAt';
    if (p.endAt && !isIso(p.endAt)) return 'invalid_endAt';
    if (type === 'event.create' && !isIso(p.startAt)) return 'missing_startAt';
  }
  if (p.alarms && !Array.isArray(p.alarms)) return 'invalid_alarms';
  return null;
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    let size = 0;
    const chunks = [];
    req.on('data', (chunk) => {
      size += chunk.length;
      if (size > MAX_BODY) {
        reject(new Error('body_too_large'));
        req.destroy();
      } else {
        chunks.push(chunk);
      }
    });
    req.on('end', () => {
      try {
        const text = Buffer.concat(chunks).toString('utf8');
        resolve(JSON.parse(text || '{}'));
      } catch {
        reject(new Error('invalid_json'));
      }
    });
    req.on('error', reject);
  });
}

function writeJson(file, obj) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  const tmp = `${file}.tmp`;
  fs.writeFileSync(tmp, JSON.stringify(obj));
  fs.renameSync(tmp, file);
}

function readJsonFile(file) {
  try { return JSON.parse(fs.readFileSync(file, 'utf8')); } catch { return null; }
}

function listFiles(dir) {
  try { return fs.readdirSync(dir).filter((f) => f.endsWith('.json')).sort(); } catch { return []; }
}

function commandPath(device, id, createdAtMs) {
  return path.join(DATA_DIR, 'cmd', device, `${String(createdAtMs).padStart(13, '0')}-${id}.json`);
}

function indexPath(device, id) {
  return path.join(DATA_DIR, 'idx', device, `${id}.json`);
}

async function handlePostCommand(req, res) {
  if (!isAgent(req)) return send(res, 401, { ok: false, error: 'unauthorized' });
  let body;
  try { body = await readBody(req); } catch (e) { return send(res, 400, { ok: false, error: e.message }); }

  if (!validId(body.id)) return send(res, 400, { ok: false, error: 'invalid_id' });
  if (!validDevice(body.device)) return send(res, 400, { ok: false, error: 'invalid_device' });
  if (!TYPES.has(body.type)) return send(res, 400, { ok: false, error: 'invalid_type' });
  const payload = body.payload || {};
  const perr = validatePayload(body.type, payload);
  if (perr) return send(res, 400, { ok: false, error: perr });

  const createdAt = isIso(body.createdAt) ? new Date(body.createdAt).toISOString() : new Date().toISOString();
  const createdAtMs = Date.parse(createdAt);
  const file = commandPath(body.device, body.id, createdAtMs);

  // 幂等以索引为准：同一 id 即使换了 createdAt 重提，也只入队一次
  if (fs.existsSync(indexPath(body.device, body.id)) || fs.existsSync(file)) {
    return send(res, 200, { ok: true, duplicated: true, id: body.id });
  }

  const record = {
    id: body.id,
    device: body.device,
    type: body.type,
    payload,
    createdAt,
    status: 'pending',
    queuedAt: new Date().toISOString(),
  };
  writeJson(file, record);
  writeJson(indexPath(body.device, body.id), { file });
  return send(res, 202, { ok: true, id: body.id });
}

function handleGetCommands(url, req, res) {
  if (!isAny(req)) return send(res, 401, { ok: false, error: 'unauthorized' });
  const device = url.searchParams.get('device') || '';
  if (!validDevice(device)) return send(res, 400, { ok: false, error: 'invalid_device' });
  const limit = Math.min(Math.max(Number(url.searchParams.get('limit') || 50) || 50, 1), 200);
  const includeAll = url.searchParams.get('status') === 'all';

  const dir = path.join(DATA_DIR, 'cmd', device);
  const commands = [];
  for (const name of listFiles(dir)) {
    if (commands.length >= limit) break;
    const c = readJsonFile(path.join(dir, name));
    if (!c) continue;
    if (!includeAll && c.status !== 'pending') continue;
    commands.push(c);
  }
  return send(res, 200, { ok: true, commands });
}

async function handlePostReceipt(req, res) {
  if (!isAny(req)) return send(res, 401, { ok: false, error: 'unauthorized' });
  let body;
  try { body = await readBody(req); } catch (e) { return send(res, 400, { ok: false, error: e.message }); }

  if (!validDevice(body.device)) return send(res, 400, { ok: false, error: 'invalid_device' });
  if (!validId(body.commandId)) return send(res, 400, { ok: false, error: 'invalid_commandId' });
  const status = String(body.status || '');
  if (!['ok', 'failed', 'skipped'].includes(status)) {
    return send(res, 400, { ok: false, error: 'invalid_status' });
  }

  const executedAt = isIso(body.executedAt) ? new Date(body.executedAt).toISOString() : new Date().toISOString();
  const receipt = {
    device: body.device,
    commandId: body.commandId,
    status,
    ekIdentifier: typeof body.ekIdentifier === 'string' ? body.ekIdentifier : null,
    error: body.error ? String(body.error).slice(0, 1000) : null,
    executedAt,
    receivedAt: new Date().toISOString(),
  };
  const file = path.join(
    DATA_DIR, 'rcpt', body.device,
    `${String(Date.parse(executedAt)).padStart(13, '0')}-${body.commandId}-${Math.random().toString(16).slice(2, 8)}.json`
  );
  writeJson(file, receipt);

  const idx = readJsonFile(indexPath(body.device, body.commandId));
  if (idx && idx.file) {
    const cmd = readJsonFile(idx.file);
    if (cmd) {
      cmd.status = status === 'ok' ? 'done' : status;
      cmd.ackedAt = receipt.receivedAt;
      writeJson(idx.file, cmd);
    }
  }
  return send(res, 200, { ok: true, commandId: body.commandId, status });
}

function handleGetReceipts(url, req, res) {
  if (!isAny(req)) return send(res, 401, { ok: false, error: 'unauthorized' });
  const device = url.searchParams.get('device') || '';
  if (!validDevice(device)) return send(res, 400, { ok: false, error: 'invalid_device' });
  const sinceRaw = url.searchParams.get('since');
  const since = sinceRaw && isIso(sinceRaw) ? Date.parse(sinceRaw) : 0;
  const limit = Math.min(Math.max(Number(url.searchParams.get('limit') || 50) || 50, 1), 200);

  const dir = path.join(DATA_DIR, 'rcpt', device);
  const receipts = [];
  for (const name of listFiles(dir)) {
    if (receipts.length >= limit) break;
    const r = readJsonFile(path.join(dir, name));
    if (!r) continue;
    const ts = Date.parse(r.receivedAt || r.executedAt);
    if (Number.isNaN(ts) || ts < since) continue;
    receipts.push(r);
  }
  return send(res, 200, { ok: true, receipts });
}

const server = http.createServer(async (req, res) => {
  let url;
  try {
    url = new URL(req.url, `http://${req.headers.host || 'localhost'}`);
  } catch {
    return send(res, 400, { ok: false, error: 'bad_url' });
  }
  const route = url.pathname.replace(/\/+$/, '') || '/';

  try {
    if (req.method === 'GET' && (route === '/' || route === '/health')) {
      return send(res, 200, {
        ok: true,
        service: 'reminder-bridge',
        time: new Date().toISOString(),
      });
    }
    if (req.method === 'POST' && route === '/v1/commands') return await handlePostCommand(req, res);
    if (req.method === 'GET' && route === '/v1/commands') return handleGetCommands(url, req, res);
    if (req.method === 'POST' && route === '/v1/receipts') return await handlePostReceipt(req, res);
    if (req.method === 'GET' && route === '/v1/receipts') return handleGetReceipts(url, req, res);
    return send(res, 404, { ok: false, error: 'not_found' });
  } catch (err) {
    console.error(err);
    return send(res, 500, { ok: false, error: 'internal', message: String(err && err.message || err) });
  }
});

server.requestTimeout = 15_000;
server.headersTimeout = 10_000;

server.listen(PORT, HOST, () => {
  console.log(`reminder-bridge listening on http://${HOST}:${PORT}`);
  console.log(`data dir: ${DATA_DIR}`);
});

// 简单清理：每分钟扫一次过期指令（30 天）
setInterval(() => {
  const cutoff = Date.now() - TTL_MS;
  for (const sub of ['cmd', 'rcpt']) {
    const root = path.join(DATA_DIR, sub);
    let devices = [];
    try { devices = fs.readdirSync(root); } catch { continue; }
    for (const dev of devices) {
      const dir = path.join(root, dev);
      for (const name of listFiles(dir)) {
        const file = path.join(dir, name);
        const ts = Number(name.slice(0, 13));
        if (Number.isFinite(ts) && ts < cutoff) {
          try { fs.unlinkSync(file); } catch { /* ignore */ }
        }
      }
    }
  }
}, 60_000).unref();
