/**
 * Reminder Bridge — 云端指令信箱（Cloudflare Worker + KV 版）
 *
 * 绑定：
 *   KV            KV 命名空间
 *   AGENT_TOKEN   云端口令（secret）
 *   DEVICE_TOKEN  手机口令（secret）
 *
 * 接口与 node-server.js 完全一致：
 *   GET  /health
 *   POST /v1/commands     (agent)
 *   GET  /v1/commands?device=&limit=&status=   (agent 或 device)
 *   POST /v1/receipts     (agent 或 device)
 *   GET  /v1/receipts?device=&since=&limit=    (agent 或 device)
 */

const TTL = 60 * 60 * 24 * 30;
const MAX_BODY = 32 * 1024;

const TYPES = new Set([
  'reminder.create', 'reminder.update', 'reminder.delete',
  'event.create', 'event.update', 'event.delete',
]);

const json = (body, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: {
      'content-type': 'application/json; charset=utf-8',
      'cache-control': 'no-store',
    },
  });

const bearer = (req) => {
  const h = req.headers.get('authorization') || '';
  return h.startsWith('Bearer ') ? h.slice(7).trim() : '';
};

const safeEqual = (a, b) => {
  if (typeof a !== 'string' || typeof b !== 'string' || a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
};

const isIso = (s) => typeof s === 'string' && s.length >= 10 && !Number.isNaN(Date.parse(s));
const validDevice = (s) => typeof s === 'string' && /^[A-Za-z0-9_-]{3,64}$/.test(s);
const validId = (s) => typeof s === 'string' && /^[A-Za-z0-9_.:-]{6,96}$/.test(s);

function check(req, env, kind) {
  const expected = kind === 'agent' ? env.AGENT_TOKEN : env.DEVICE_TOKEN;
  if (!expected) return json({ ok: false, error: 'server_not_configured' }, 500);
  if (!safeEqual(bearer(req), expected)) return json({ ok: false, error: 'unauthorized' }, 401);
  return null;
}

function checkAny(req, env) {
  const agent = env.AGENT_TOKEN && safeEqual(bearer(req), env.AGENT_TOKEN);
  const device = env.DEVICE_TOKEN && safeEqual(bearer(req), env.DEVICE_TOKEN);
  if (!agent && !device) return json({ ok: false, error: 'unauthorized' }, 401);
  return null;
}

async function readJson(req) {
  const text = await req.text();
  if (text.length > MAX_BODY) throw new Error('body_too_large');
  return JSON.parse(text || '{}');
}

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

async function postCommand(req, env) {
  const bad = check(req, env, 'agent');
  if (bad) return bad;

  let body;
  try { body = await readJson(req); } catch (e) { return json({ ok: false, error: e.message }, 400); }

  if (!validId(body.id)) return json({ ok: false, error: 'invalid_id' }, 400);
  if (!validDevice(body.device)) return json({ ok: false, error: 'invalid_device' }, 400);
  if (!TYPES.has(body.type)) return json({ ok: false, error: 'invalid_type' }, 400);
  const payload = body.payload || {};
  const perr = validatePayload(body.type, payload);
  if (perr) return json({ ok: false, error: perr }, 400);

  const createdAt = isIso(body.createdAt) ? new Date(body.createdAt).toISOString() : new Date().toISOString();
  const ts = String(Date.parse(createdAt) || Date.now()).padStart(13, '0');
  const key = `cmd/${body.device}/${ts}-${body.id}`;

  if (await env.KV.get(key)) {
    return json({ ok: true, duplicated: true, id: body.id });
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
  await env.KV.put(key, JSON.stringify(record), { expirationTtl: TTL });
  await env.KV.put(`idx/${body.device}/${body.id}`, key, { expirationTtl: TTL });
  return json({ ok: true, id: body.id }, 202);
}

async function listCommands(req, env) {
  const bad = checkAny(req, env);
  if (bad) return bad;

  const url = new URL(req.url);
  const device = url.searchParams.get('device') || '';
  if (!validDevice(device)) return json({ ok: false, error: 'invalid_device' }, 400);
  const limit = Math.min(Math.max(Number(url.searchParams.get('limit') || 50) || 50, 1), 200);
  const includeAll = url.searchParams.get('status') === 'all';

  const listing = await env.KV.list({ prefix: `cmd/${device}/`, limit: 1000 });
  const commands = [];
  for (const k of listing.keys) {
    if (commands.length >= limit) break;
    const raw = await env.KV.get(k.name);
    if (!raw) continue;
    let c;
    try { c = JSON.parse(raw); } catch { continue; }
    if (!includeAll && c.status !== 'pending') continue;
    commands.push(c);
  }
  return json({
    ok: true,
    commands,
    truncated: listing.list_complete === false,
  });
}

async function postReceipt(req, env) {
  const bad = checkAny(req, env);
  if (bad) return bad;

  let body;
  try { body = await readJson(req); } catch (e) { return json({ ok: false, error: e.message }, 400); }

  if (!validDevice(body.device)) return json({ ok: false, error: 'invalid_device' }, 400);
  if (!validId(body.commandId)) return json({ ok: false, error: 'invalid_commandId' }, 400);
  const status = String(body.status || '');
  if (!['ok', 'failed', 'skipped'].includes(status)) {
    return json({ ok: false, error: 'invalid_status' }, 400);
  }

  const executedAt = isIso(body.executedAt) ? new Date(body.executedAt).toISOString() : new Date().toISOString();
  const ts = String(Date.parse(executedAt) || Date.now()).padStart(13, '0');
  const receipt = {
    device: body.device,
    commandId: body.commandId,
    status,
    ekIdentifier: typeof body.ekIdentifier === 'string' ? body.ekIdentifier : null,
    error: body.error ? String(body.error).slice(0, 1000) : null,
    executedAt,
    receivedAt: new Date().toISOString(),
  };
  await env.KV.put(
    `rcpt/${body.device}/${ts}-${body.commandId}`,
    JSON.stringify(receipt),
    { expirationTtl: TTL }
  );

  const idxKey = await env.KV.get(`idx/${body.device}/${body.commandId}`);
  if (idxKey) {
    const raw = await env.KV.get(idxKey);
    if (raw) {
      try {
        const cmd = JSON.parse(raw);
        cmd.status = status === 'ok' ? 'done' : status;
        cmd.ackedAt = receipt.receivedAt;
        await env.KV.put(idxKey, JSON.stringify(cmd), { expirationTtl: TTL });
      } catch { /* ignore */ }
    }
  }
  return json({ ok: true, commandId: body.commandId, status });
}

async function listReceipts(req, env) {
  const bad = checkAny(req, env);
  if (bad) return bad;

  const url = new URL(req.url);
  const device = url.searchParams.get('device') || '';
  if (!validDevice(device)) return json({ ok: false, error: 'invalid_device' }, 400);
  const sinceRaw = url.searchParams.get('since');
  const since = sinceRaw && isIso(sinceRaw) ? Date.parse(sinceRaw) : 0;
  const limit = Math.min(Math.max(Number(url.searchParams.get('limit') || 50) || 50, 1), 200);

  const listing = await env.KV.list({ prefix: `rcpt/${device}/`, limit: 1000 });
  const receipts = [];
  for (const k of listing.keys) {
    if (receipts.length >= limit) break;
    const raw = await env.KV.get(k.name);
    if (!raw) continue;
    let r;
    try { r = JSON.parse(raw); } catch { continue; }
    if (since && Date.parse(r.receivedAt || r.executedAt) < since) continue;
    receipts.push(r);
  }
  return json({ ok: true, receipts });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const route = url.pathname.replace(/\/+$/, '') || '/';
    try {
      if (request.method === 'GET' && (route === '/' || route === '/health')) {
        return json({ ok: true, service: 'reminder-bridge', time: new Date().toISOString() });
      }
      if (request.method === 'POST' && route === '/v1/commands') return await postCommand(request, env);
      if (request.method === 'GET' && route === '/v1/commands') return await listCommands(request, env);
      if (request.method === 'POST' && route === '/v1/receipts') return await postReceipt(request, env);
      if (request.method === 'GET' && route === '/v1/receipts') return await listReceipts(request, env);
      return json({ ok: false, error: 'not_found' }, 404);
    } catch (err) {
      return json({ ok: false, error: 'internal', message: String(err && err.message || err) }, 500);
    }
  },
};
