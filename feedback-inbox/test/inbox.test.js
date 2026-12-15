// Runs the Worker's request handler against an in-memory SQLite database
// (node:sqlite) shaped like the D1 binding. No npm dependencies.
import { test, beforeEach } from "node:test";
import assert from "node:assert/strict";
import { createHmac, randomUUID } from "node:crypto";
import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";

import { handle } from "../src/index.js";

const SCHEMA = readFileSync(new URL("../migrations/0001_init.sql", import.meta.url), "utf8");
const KEY_CO1 = "k".repeat(40);
const KEY_CO2 = "z".repeat(40);
const ADMIN = "a".repeat(40);
const NOW = 1_800_000_000; // fixed clock, start of an hour + 0s offset handled below

function fakeD1(db) {
  return {
    prepare(sql) {
      const stmt = db.prepare(sql);
      let args = [];
      const api = {
        bind(...a) { args = a; return api; },
        async run() { const r = stmt.run(...args); return { meta: { changes: Number(r.changes) } }; },
        async first() { return stmt.get(...args) ?? null; },
        async all() { return { results: stmt.all(...args) }; },
      };
      return api;
    },
  };
}

let env;
beforeEach(() => {
  const db = new DatabaseSync(":memory:");
  db.exec(SCHEMA);
  env = {
    DB: fakeD1(db),
    SENDER_KEYS: JSON.stringify({
      co1: { key: KEY_CO1, services: ["backoffice"] },
      co2: { key: KEY_CO2, services: ["*"] },
      short: { key: "tooshort", services: ["backoffice"] },
      bare: KEY_CO1, // old flat format: ignored, never accepted
    }),
    ADMIN_TOKEN: ADMIN,
    IP_LIMIT_PER_HOUR: "100",
    SENDER_LIMIT_PER_HOUR: "3",
  };
});

function feedback(overrides = {}) {
  return {
    id: randomUUID(), service: "backoffice", category: "bug", text: "invoice issue is confusing",
    meta: { cli_version: "0.1.0", backend_version: "0.1.0" }, ...overrides,
  };
}

function signed(body, { sender = "co1", key = KEY_CO1, ts = NOW, ip = "203.0.113.5", sig } = {}) {
  const raw = typeof body === "string" ? body : JSON.stringify(body);
  const signature = sig ?? "v1=" + createHmac("sha256", key).update(`${ts}.${raw}`).digest("hex");
  return new Request("https://inbox.example/v1/feedback", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-Feedback-Sender": sender,
      "X-Feedback-Timestamp": String(ts),
      "X-Feedback-Signature": signature,
      "CF-Connecting-IP": ip,
    },
    body: raw,
  });
}

function admin(path, { method = "GET", token = ADMIN, body } = {}) {
  return new Request(`https://inbox.example${path}`, {
    method,
    headers: { Authorization: `Bearer ${token}`, "CF-Connecting-IP": "198.51.100.1", "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
  });
}

test("a correctly signed feedback is stored", async () => {
  const fb = feedback({ command: "acct invoice issue X", error_output: "Error 409: ..." });
  const res = await handle(signed(fb), env, NOW);
  assert.equal(res.status, 201);
  assert.deepEqual(await res.json(), { id: fb.id, status: "stored" });

  const row = await (await handle(admin(`/v1/feedback/${fb.id}`), env, NOW)).json();
  assert.equal(row.sender_id, "co1");
  assert.equal(row.service, "backoffice");
  assert.deepEqual(row.meta, { cli_version: "0.1.0", backend_version: "0.1.0" });
  assert.equal(row.text, fb.text);
  assert.equal(row.command, "acct invoice issue X");
  assert.equal(row.status, "open");
  assert.equal(row.source_ip, "203.0.113.5");
});

test("a retried delivery with the same id is stored once", async () => {
  const fb = feedback();
  assert.equal((await handle(signed(fb), env, NOW)).status, 201);
  const again = await handle(signed(fb), env, NOW + 5);
  assert.equal(again.status, 200);
  assert.equal((await again.json()).status, "duplicate");
  const { items } = await (await handle(admin("/v1/feedback"), env, NOW)).json();
  assert.equal(items.length, 1);
});

test("authentication failures are all a generic 401 and store nothing", async () => {
  const fb = feedback();
  const cases = [
    signed(fb, { key: KEY_CO2 }), // signed with another sender's key
    signed(fb, { sender: "unknown" }),
    signed(fb, { sender: "short", key: "tooshort" }), // keys under 32 chars are ignored
    signed(fb, { sender: "bare", key: KEY_CO1 }), // entries without a service scope are ignored
    signed(fb, { sig: "v1=deadbeef" }),
    signed(fb, { ts: NOW - 301 }), // stale: replay window is 5 minutes
    signed(fb, { ts: NOW + 301 }),
  ];
  for (const req of cases) {
    const res = await handle(req, env, NOW);
    assert.equal(res.status, 401);
    assert.deepEqual(await res.json(), { detail: "Unauthorized" });
  }
  // Tampered body: signature computed over a different text.
  const tampered = signed(fb);
  const forged = new Request(tampered, { body: JSON.stringify({ ...fb, text: "changed" }) });
  assert.equal((await handle(forged, env, NOW)).status, 401);

  const { items } = await (await handle(admin("/v1/feedback"), env, NOW)).json();
  assert.equal(items.length, 0);
});

test("unsigned requests are rejected", async () => {
  const req = new Request("https://inbox.example/v1/feedback", {
    method: "POST",
    headers: { "CF-Connecting-IP": "203.0.113.9" },
    body: JSON.stringify(feedback()),
  });
  assert.equal((await handle(req, env, NOW)).status, 401);
});

test("per-sender limit returns 429 with Retry-After", async () => {
  const t = NOW + 600; // 10 minutes into the hour window
  for (let i = 0; i < 3; i++) assert.equal((await handle(signed(feedback(), { ts: t }), env, t)).status, 201);
  const res = await handle(signed(feedback(), { ts: t }), env, t);
  assert.equal(res.status, 429);
  const windowEnd = t - (t % 3600) + 3600;
  assert.equal(res.headers.get("Retry-After"), String(windowEnd - t));
  // Another sender is not affected.
  assert.equal((await handle(signed(feedback(), { sender: "co2", key: KEY_CO2, ts: t }), env, t)).status, 201);
  // The next window accepts co1 again.
  const next = windowEnd + 1;
  assert.equal((await handle(signed(feedback(), { ts: next }), env, next)).status, 201);
});

test("per-IP limit applies before authentication", async () => {
  env.IP_LIMIT_PER_HOUR = "5";
  const bad = () => signed(feedback(), { sig: "v1=00", ip: "192.0.2.77" });
  for (let i = 0; i < 5; i++) assert.equal((await handle(bad(), env, NOW)).status, 401);
  const res = await handle(bad(), env, NOW);
  assert.equal(res.status, 429);
  assert.ok(Number(res.headers.get("Retry-After")) > 0);
  // Even a valid request from that IP waits for the window.
  assert.equal((await handle(signed(feedback(), { ip: "192.0.2.77" }), env, NOW)).status, 429);
  // Other IPs are unaffected.
  assert.equal((await handle(signed(feedback(), { ip: "192.0.2.78" }), env, NOW)).status, 201);
});

test("invalid payloads are rejected with 400 and oversized bodies with 413", async () => {
  env.SENDER_LIMIT_PER_HOUR = "100";
  for (const bad of [
    feedback({ id: "not-a-uuid" }),
    feedback({ category: "rant" }),
    feedback({ text: "   " }),
    feedback({ error_output: "x".repeat(4001) }),
    feedback({ command: 42 }),
    feedback({ service: undefined }),
    feedback({ service: "Back Office" }),
    feedback({ meta: ["x"] }),
    feedback({ meta: { "Bad-Key": "x" } }),
    feedback({ meta: { v: "x".repeat(201) } }),
    feedback({ meta: Object.fromEntries([...Array(17).keys()].map((i) => [`k${i}`, "v"])) }),
  ]) {
    assert.equal((await handle(signed(bad), env, NOW)).status, 400, JSON.stringify(bad).slice(0, 80));
  }
  assert.equal((await handle(signed("x".repeat(40 * 1024)), env, NOW)).status, 413);
});

test("read endpoints need the admin token; a sender key cannot read", async () => {
  await handle(signed(feedback()), env, NOW);
  assert.equal((await handle(admin("/v1/feedback", { token: "wrong".repeat(10) }), env, NOW)).status, 401);
  assert.equal((await handle(admin("/v1/feedback", { token: KEY_CO1 }), env, NOW)).status, 401);
  const noAuth = new Request("https://inbox.example/v1/feedback", { headers: { "CF-Connecting-IP": "1.2.3.4" } });
  assert.equal((await handle(noAuth, env, NOW)).status, 401);
  env.ADMIN_TOKEN = "";
  assert.equal((await handle(admin("/v1/feedback", { token: "" }), env, NOW)).status, 401);
});

test("maintainers can triage feedback by status", async () => {
  const fb = feedback();
  await handle(signed(fb), env, NOW);
  const patched = await handle(admin(`/v1/feedback/${fb.id}`, { method: "PATCH", body: { status: "done", note: "fixed in #52" } }), env, NOW);
  assert.equal(patched.status, 200);
  const row = await patched.json();
  assert.equal(row.status, "done");
  assert.equal(row.note, "fixed in #52");

  const open = await (await handle(admin("/v1/feedback?status=open"), env, NOW)).json();
  assert.equal(open.items.length, 0);
  const done = await (await handle(admin("/v1/feedback?status=done&sender=co1"), env, NOW)).json();
  assert.equal(done.items.length, 1);
  assert.equal((await handle(admin(`/v1/feedback/${fb.id}`, { method: "PATCH", body: { status: "bogus" } }), env, NOW)).status, 400);
  assert.equal((await handle(admin(`/v1/feedback/${randomUUID()}`, { method: "PATCH", body: { status: "done" } }), env, NOW)).status, 404);
});

// Same vector as backend/tests/unit/test_feedback_signing.py: the backend relay's
// signature must be accepted byte for byte.
test("accepts the backend relay's signature format (shared test vector)", async () => {
  const raw = '{"id":"0b6e3c1e-4f0a-4d3e-9a51-2f7d8c9e1a10","service":"backoffice","category":"idea","text":"Add acct report cashflow","meta":{"backend_version":"0.1.0"}}';
  const sig = "v1=a379e0f9b2009f735a5828251f3bf9d0569de4e613709266e6717aa68ddacbc6";
  const res = await handle(signed(raw, { sig, ts: NOW }), env, NOW);
  assert.equal(res.status, 201);
});

test("a sender key only posts for the services it is scoped to", async () => {
  const other = feedback({ service: "wallet-app" });
  const res = await handle(signed(other), env, NOW); // co1 is scoped to backoffice
  assert.equal(res.status, 403);
  assert.match((await res.json()).detail, /may not post feedback for service 'wallet-app'/);
  // A "*" sender may post for any service, and the read API filters by service.
  assert.equal((await handle(signed(other, { sender: "co2", key: KEY_CO2 }), env, NOW)).status, 201);
  assert.equal((await handle(signed(feedback()), env, NOW)).status, 201);
  const wallet = await (await handle(admin("/v1/feedback?service=wallet-app"), env, NOW)).json();
  assert.deepEqual(wallet.items.map((i) => i.service), ["wallet-app"]);
  const all = await (await handle(admin("/v1/feedback"), env, NOW)).json();
  assert.equal(all.items.length, 2);
});
