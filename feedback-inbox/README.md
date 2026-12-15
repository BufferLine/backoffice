# feedback-inbox

Cloudflare Worker + D1 that receives operator feedback from backoffice deployments.
Design, payload and security model: [docs/feedback.md](../docs/feedback.md).

| Route | Auth | Purpose |
|-------|------|---------|
| `POST /v1/feedback` | per-sender HMAC (`X-Feedback-*` headers) | store feedback (201 stored, 200 duplicate id) |
| `GET /v1/feedback?status=&sender=&limit=` | `Authorization: Bearer $ADMIN_TOKEN` | list, newest first |
| `GET /v1/feedback/:id` | admin token | one item |
| `PATCH /v1/feedback/:id` `{"status","note"}` | admin token | triage: `open` / `triaged` / `done` / `wontfix` |
| `GET /health` | none | liveness |

Every route is rate limited per IP; `POST` is also limited per sender (429 + `Retry-After`).

## Deploy

```bash
cd feedback-inbox
npx wrangler login
npx wrangler d1 create backoffice-feedback          # copy database_id into wrangler.toml
npx wrangler d1 migrations apply backoffice-feedback --remote
openssl rand -hex 32 | npx wrangler secret put ADMIN_TOKEN
npx wrangler secret put SENDER_KEYS                  # paste {"co1":"<key>","co2":"<key>"}
npx wrangler deploy
```

The URL to give senders is `https://<worker host>/v1/feedback`.

## Senders

- **Add:** `openssl rand -hex 32` for the key, add `"<sender-id>": "<key>"` to the JSON and
  run `npx wrangler secret put SENDER_KEYS` again (keep the JSON in your password manager;
  secrets cannot be read back). Give the id and key to that deployment's operator for
  `FEEDBACK_SENDER_ID` / `FEEDBACK_SENDER_KEY`.
- **Revoke:** remove the entry and put the secret again. Keys shorter than 32 characters
  are ignored.

## Test

```bash
npm test          # node >= 22.13, no npm install: runs the handler against node:sqlite
```
