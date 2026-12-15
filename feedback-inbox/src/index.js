// Feedback inbox: a Cloudflare Worker that receives operator feedback from
// backoffice deployments and stores it in D1 for the maintainers.
//
// Write path (senders): POST /v1/feedback, signed per sender with HMAC-SHA256.
// Read path (maintainers / their agent): GET /v1/feedback, GET|PATCH /v1/feedback/:id,
// with a separate admin bearer token. A sender key can only write, never read,
// so a leaked key never exposes other senders' feedback.

const MAX_BODY_BYTES = 32 * 1024;
const MAX_SKEW_SECONDS = 300;
const HOUR = 3600;
const STATUSES = ["open", "triaged", "done", "wontfix"];
const CATEGORIES = ["bug", "idea", "question", "other"];
const SENDER_ID = /^[A-Za-z0-9_.-]{1,64}$/;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
// Field limits mirror the backend relay's schema.
const LIMITS = { text: 4000, command: 500, error_output: 4000, cli_version: 64, backend_version: 64 };

export default {
  async fetch(request, env) {
    try {
      return await handle(request, env, Math.floor(Date.now() / 1000));
    } catch (err) {
      console.error("feedback-inbox error", err && err.stack ? err.stack : err);
      return json({ detail: "Internal error" }, 500);
    }
  },

  // Cron trigger: drop rate-limit windows that ended more than a day ago.
  async scheduled(_event, env) {
    const now = Math.floor(Date.now() / 1000);
    await env.DB.prepare("DELETE FROM rate_limits WHERE window_start < ?").bind(now - 24 * HOUR).run();
  },
};

export async function handle(request, env, now) {
  const url = new URL(request.url);
  const ip = request.headers.get("CF-Connecting-IP") || "unknown";

  // Per-IP limit first, on every route, before any authentication work:
  // unauthenticated spam is throttled without touching the feedback table.
  const ipLimit = intVar(env.IP_LIMIT_PER_HOUR, 120);
  const ipCheck = await hit(env.DB, `ip:${ip}`, ipLimit, HOUR, now);
  if (!ipCheck.ok) return tooMany(ipCheck.retryAfter, "Too many requests from this IP");

  if (url.pathname === "/v1/feedback" && request.method === "POST") {
    return receive(request, env, now, ip);
  }
  if (url.pathname === "/v1/feedback" && request.method === "GET") {
    if (!(await isAdmin(request, env))) return unauthorized();
    return list(url, env);
  }
  const m = url.pathname.match(/^\/v1\/feedback\/([^/]+)$/);
  if (m && (request.method === "GET" || request.method === "PATCH")) {
    if (!(await isAdmin(request, env))) return unauthorized();
    if (!UUID.test(m[1])) return json({ detail: "Not found" }, 404);
    return request.method === "GET" ? getOne(m[1], env) : update(m[1], request, env, now);
  }
  if (url.pathname === "/health") return json({ status: "ok" });
  return json({ detail: "Not found" }, 404);
}

// ── Write path ──────────────────────────────────────────────────────────────

async function receive(request, env, now, ip) {
  const raw = await readBody(request);
  if (raw === null) return json({ detail: `Body larger than ${MAX_BODY_BYTES} bytes` }, 413);

  const sender = request.headers.get("X-Feedback-Sender") || "";
  const tsHeader = request.headers.get("X-Feedback-Timestamp") || "";
  const sigHeader = request.headers.get("X-Feedback-Signature") || "";
  const key = SENDER_ID.test(sender) ? senderKeys(env)[sender] : undefined;
  const ts = /^\d{1,12}$/.test(tsHeader) ? Number(tsHeader) : NaN;

  // One generic 401 for every authentication failure, so a caller cannot probe
  // which sender ids exist.
  if (!key || !Number.isFinite(ts) || Math.abs(now - ts) > MAX_SKEW_SECONDS) return unauthorized();
  const expected = "v1=" + (await hmacHex(key, `${tsHeader}.${raw}`));
  if (!timingSafeEqual(expected, sigHeader)) return unauthorized();

  const senderLimit = intVar(env.SENDER_LIMIT_PER_HOUR, 20);
  const senderCheck = await hit(env.DB, `sender:${sender}`, senderLimit, HOUR, now);
  if (!senderCheck.ok) return tooMany(senderCheck.retryAfter, "Too much feedback from this sender");

  let body;
  try {
    body = JSON.parse(raw);
  } catch {
    return json({ detail: "Body is not JSON" }, 400);
  }
  const problem = validate(body);
  if (problem) return json({ detail: problem }, 400);

  const receivedAt = new Date(now * 1000).toISOString();
  // The sender generates the id, so a retried delivery is stored once.
  const res = await env.DB.prepare(
    `INSERT INTO feedback (id, sender_id, category, text, command, error_output, cli_version,
       backend_version, sent_at, received_at, source_ip, status)
     VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open')
     ON CONFLICT(id) DO NOTHING`,
  )
    .bind(
      body.id.toLowerCase(), sender, body.category, body.text,
      body.command ?? null, body.error_output ?? null, body.cli_version ?? null,
      body.backend_version ?? null, new Date(ts * 1000).toISOString(), receivedAt, ip,
    )
    .run();
  const created = (res.meta && res.meta.changes) > 0;
  return json({ id: body.id.toLowerCase(), status: created ? "stored" : "duplicate" }, created ? 201 : 200);
}

function validate(body) {
  if (!body || typeof body !== "object" || Array.isArray(body)) return "Body must be a JSON object";
  if (typeof body.id !== "string" || !UUID.test(body.id)) return "id must be a UUID";
  if (!CATEGORIES.includes(body.category)) return `category must be one of ${CATEGORIES.join(", ")}`;
  if (typeof body.text !== "string" || !body.text.trim()) return "text is required";
  for (const [field, max] of Object.entries(LIMITS)) {
    const v = body[field];
    if (v === undefined || v === null) continue;
    if (typeof v !== "string") return `${field} must be a string`;
    if (v.length > max) return `${field} is longer than ${max} characters`;
  }
  return null;
}

// ── Read path (maintainers) ─────────────────────────────────────────────────

async function list(url, env) {
  const status = url.searchParams.get("status");
  const sender = url.searchParams.get("sender");
  const limit = Math.min(Math.max(intVar(url.searchParams.get("limit"), 50), 1), 200);
  if (status && !STATUSES.includes(status)) return json({ detail: `status must be one of ${STATUSES.join(", ")}` }, 400);
  const where = [];
  const args = [];
  if (status) { where.push("status = ?"); args.push(status); }
  if (sender) { where.push("sender_id = ?"); args.push(sender); }
  const sql = `SELECT * FROM feedback ${where.length ? "WHERE " + where.join(" AND ") : ""}
               ORDER BY received_at DESC LIMIT ?`;
  const { results } = await env.DB.prepare(sql).bind(...args, limit).all();
  return json({ items: results || [] });
}

async function getOne(id, env) {
  const row = await env.DB.prepare("SELECT * FROM feedback WHERE id = ?").bind(id.toLowerCase()).first();
  return row ? json(row) : json({ detail: "Not found" }, 404);
}

async function update(id, request, env, now) {
  let body;
  try {
    body = JSON.parse((await readBody(request)) ?? "");
  } catch {
    return json({ detail: "Body is not JSON" }, 400);
  }
  if (!body || typeof body !== "object") return json({ detail: "Body must be a JSON object" }, 400);
  if (body.status !== undefined && !STATUSES.includes(body.status)) {
    return json({ detail: `status must be one of ${STATUSES.join(", ")}` }, 400);
  }
  if (body.note !== undefined && (typeof body.note !== "string" || body.note.length > 4000)) {
    return json({ detail: "note must be a string of at most 4000 characters" }, 400);
  }
  if (body.status === undefined && body.note === undefined) return json({ detail: "Nothing to update" }, 400);
  const res = await env.DB.prepare(
    `UPDATE feedback SET status = COALESCE(?, status), note = COALESCE(?, note), updated_at = ?
     WHERE id = ?`,
  )
    .bind(body.status ?? null, body.note ?? null, new Date(now * 1000).toISOString(), id.toLowerCase())
    .run();
  if (!(res.meta && res.meta.changes > 0)) return json({ detail: "Not found" }, 404);
  return getOne(id, env);
}

async function isAdmin(request, env) {
  const auth = request.headers.get("Authorization") || "";
  const token = auth.startsWith("Bearer ") ? auth.slice(7) : "";
  // An unset or short admin token disables the read path instead of opening it.
  if (!env.ADMIN_TOKEN || env.ADMIN_TOKEN.length < 32 || !token) return false;
  return timingSafeEqual(await sha256Hex(env.ADMIN_TOKEN), await sha256Hex(token));
}

// ── Rate limiting (fixed one-hour windows in D1) ────────────────────────────

export async function hit(db, bucket, limit, windowSeconds, now) {
  const windowStart = now - (now % windowSeconds);
  // One row per bucket: requests over the limit update a counter instead of
  // inserting rows, so a flood cannot grow the table.
  const row = await db
    .prepare(
      `INSERT INTO rate_limits (bucket, window_start, count) VALUES (?, ?, 1)
       ON CONFLICT(bucket) DO UPDATE SET
         count = CASE WHEN rate_limits.window_start = excluded.window_start THEN rate_limits.count + 1 ELSE 1 END,
         window_start = excluded.window_start
       RETURNING count`,
    )
    .bind(bucket, windowStart)
    .first();
  const count = row ? Number(row.count) : 1;
  return { ok: count <= limit, retryAfter: windowStart + windowSeconds - now };
}

// ── Helpers ─────────────────────────────────────────────────────────────────

function senderKeys(env) {
  // SENDER_KEYS is a Worker secret: {"sender-id": "key", ...}. Revoking a sender
  // means removing its entry and re-putting the secret.
  try {
    const parsed = JSON.parse(env.SENDER_KEYS || "{}");
    const keys = {};
    for (const [id, key] of Object.entries(parsed)) {
      if (SENDER_ID.test(id) && typeof key === "string" && key.length >= 32) keys[id] = key;
    }
    return keys;
  } catch {
    return {};
  }
}

async function readBody(request) {
  const declared = Number(request.headers.get("Content-Length") || "0");
  if (declared > MAX_BODY_BYTES) return null;
  const buf = await request.arrayBuffer();
  if (buf.byteLength > MAX_BODY_BYTES) return null;
  return new TextDecoder().decode(buf);
}

async function hmacHex(key, message) {
  const enc = new TextEncoder();
  const k = await crypto.subtle.importKey("raw", enc.encode(key), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return toHex(await crypto.subtle.sign("HMAC", k, enc.encode(message)));
}

async function sha256Hex(s) {
  return toHex(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(s)));
}

function toHex(buf) {
  return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function timingSafeEqual(a, b) {
  if (typeof a !== "string" || typeof b !== "string" || a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

function intVar(v, fallback) {
  const n = Number.parseInt(v ?? "", 10);
  return Number.isFinite(n) && n > 0 ? n : fallback;
}

function json(data, status = 200, headers = {}) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

function unauthorized() {
  return json({ detail: "Unauthorized" }, 401);
}

function tooMany(retryAfter, detail) {
  return json({ detail }, 429, { "Retry-After": String(Math.max(1, retryAfter)) });
}
