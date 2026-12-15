# BufferLine feedback inbox

A Cloudflare Worker + D1 that receives user and operator feedback from **any BufferLine
service** and keeps it for the maintainers, whose agent reads and triages it through a small
API. The backoffice is the first sender (`acct feedback send`, see
[docs/feedback.md](../docs/feedback.md)); this file is the contract for every other service.

| Route | Auth | Purpose |
|-------|------|---------|
| `POST /v1/feedback` | per-sender HMAC (`X-Feedback-*` headers) | store feedback (201 stored, 200 duplicate id) |
| `GET /v1/feedback?service=&status=&sender=&limit=` | `Authorization: Bearer $ADMIN_TOKEN` | list, newest first (limit ≤ 200) |
| `GET /v1/feedback/:id` | admin token | one item |
| `PATCH /v1/feedback/:id` `{"status","note"}` | admin token | triage: `open` / `triaged` / `done` / `wontfix` |
| `GET /health` | none | liveness |

## Sending feedback from a service

Send from your **server**, never from a browser, mobile app or CLI: whoever holds the sender
key can post as that sender. Relay end-user feedback through your own backend, as the
backoffice does.

### Body (JSON, at most 32 KiB)

| Field | Required | Rules |
|-------|----------|-------|
| `id` | yes | UUID you generate per feedback; a retry with the same id is stored once |
| `service` | yes | your service's slug, `[a-z0-9][a-z0-9-]{0,63}`, e.g. `backoffice` |
| `category` | yes | `bug`, `idea`, `question`, `other` |
| `text` | yes | what the user wrote, 1-4000 characters |
| `command` | no | the action/command/screen it is about, ≤ 500 |
| `error_output` | no | the error the user saw, ≤ 4000 |
| `meta` | no | object of string values, ≤ 16 keys matching `[a-z0-9_]{1,40}`, values ≤ 200, e.g. `{"app_version":"1.4.2","platform":"ios"}` |

Send only what the user chose to send plus minimal metadata. Never attach records, balances,
customer data or credentials automatically.

### Signature

```
X-Feedback-Sender:    <sender id>
X-Feedback-Timestamp: <unix seconds>
X-Feedback-Signature: v1=<lowercase hex HMAC-SHA256(sender key, "<timestamp>.<raw body bytes>")>
```

Sign the exact bytes you send. Requests more than 5 minutes off the inbox's clock are
rejected. Test vector (key `"k"` × 40, timestamp `1800000000`):

```
body: {"id":"0b6e3c1e-4f0a-4d3e-9a51-2f7d8c9e1a10","service":"backoffice","category":"idea","text":"Add acct report cashflow","meta":{"backend_version":"0.1.0"}}
sig:  v1=a379e0f9b2009f735a5828251f3bf9d0569de4e613709266e6717aa68ddacbc6
```

### Responses

| Status | Meaning |
|--------|---------|
| 201 `{"id","status":"stored"}` / 200 `{"status":"duplicate"}` | received |
| 400 | invalid body (`detail` says which field) |
| 401 | unknown sender, bad signature or stale timestamp (deliberately not more specific) |
| 403 | this sender is not allowed to post for that `service` |
| 413 | body over 32 KiB |
| 429 + `Retry-After` (seconds) | rate limited: per IP (all requests, before auth) or per sender |

Retry only 5xx and network errors, with the same `id`. On 429, wait `Retry-After`.

## Senders

`SENDER_KEYS` (a Worker secret) maps each sender to its key and the services it may post for:

```json
{
  "backoffice-co1": {"key": "<openssl rand -hex 32>", "services": ["backoffice"]},
  "backoffice-co2": {"key": "...", "services": ["backoffice"]},
  "wallet-api":     {"key": "...", "services": ["wallet-app"]}
}
```

- One sender per deployment (or per entity), so one can be limited or revoked alone.
- `"services": ["*"]` allows any service; prefer naming them. Entries without a `services`
  list, or with a key under 32 characters, are ignored.
- **Add/revoke:** edit the JSON (keep it in your password manager; secrets cannot be read
  back) and run `npx wrangler secret put SENDER_KEYS` again.
- Keys can only write. Reading needs `ADMIN_TOKEN`, so a leaked sender key exposes nothing.

## Rate limits

Fixed one-hour windows counted in D1 (one counter row per bucket; requests over the limit
never add rows):

| Variable | Default | Counts |
|----------|---------|--------|
| `IP_LIMIT_PER_HOUR` | 120 | every request from an IP, before authentication |
| `SENDER_LIMIT_PER_HOUR` | 20 | authenticated feedback per sender |

A cron trigger deletes counters older than a day.

## Deploy

```bash
cd feedback-inbox
npx wrangler login
npx wrangler d1 create bufferline-feedback            # copy database_id into wrangler.toml
npx wrangler d1 migrations apply bufferline-feedback --remote
openssl rand -hex 32 | npx wrangler secret put ADMIN_TOKEN
npx wrangler secret put SENDER_KEYS                    # paste the JSON above
npx wrangler deploy
```

Senders post to `https://<worker host>/v1/feedback`.

## Reading (maintainers' agent)

```bash
curl -H "Authorization: Bearer $ADMIN_TOKEN" "https://<host>/v1/feedback?service=backoffice&status=open"
curl -X PATCH -H "Authorization: Bearer $ADMIN_TOKEN" -H "Content-Type: application/json" \
  -d '{"status":"done","note":"fixed in backoffice#60"}' "https://<host>/v1/feedback/<id>"
```

## Test

```bash
npm test          # node >= 22.13, no npm install: runs the handler against node:sqlite
```
