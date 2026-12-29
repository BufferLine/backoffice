# Server Setup

Production deployment guide for Backoffice: the public setup, with Cloudflare Tunnel,
Supabase and Cloudflare R2.

Choosing something else? [Choosing a setup](self-hosting.md) compares the options. Other
databases (Docker, Homebrew, apt, Neon, RDS) and the database user's `CREATEROLE`:
[Database](database.md). MinIO or AWS S3: [Storage](storage.md). Private, reachable only
from your own devices: [Tailscale](tailscale.md) instead of sections 5 and 7.

## Architecture Overview

```
Internet → Cloudflare (DNS + SSL) → Cloudflare Tunnel → Nginx (localhost) → Backend + Frontend
```

Traffic never touches your server's public ports. Cloudflare Tunnel creates an outbound-only encrypted connection, so no firewall inbound rules are needed.

---

## Prerequisites

- A server or Mac mini running macOS or Linux (Apple Silicon works well)
- Python 3.12+ and Git installed
- [Cloudflare account](https://cloudflare.com) with a domain
- [Supabase](https://supabase.com) account (managed PostgreSQL) — or self-host PostgreSQL
- [Cloudflare R2](https://developers.cloudflare.com/r2/) bucket (S3-compatible object storage)
- PostgreSQL client tools (`pg_dump`, at the server's major version or newer) and [age](https://age-encryption.org), for backups

---

## 1. Database — Supabase

1. Create a new Supabase project at [app.supabase.com](https://app.supabase.com)
2. Open **Connect** in the project dashboard
3. Copy a pooler connection string (URI format). Copy the host as shown: the
   `aws-<n>-` prefix differs between projects.
   ```
   postgresql://postgres.[ref]:[password]@aws-0-[region].pooler.supabase.com:5432/postgres
   ```
4. Replace `postgresql://` with `postgresql+asyncpg://` for async use:
   ```
   DATABASE_URL=postgresql+asyncpg://postgres.[ref]:[password]@aws-0-[region].pooler.supabase.com:5432/postgres
   ```

Port 5432 is Supabase's session pooler, 6543 its transaction pooler (the one
`.env.production.example` uses); both work. Supabase's `postgres` user has the
`CREATEROLE` the migrations need. Details and other databases: [Database](database.md).

---

## 2. Storage — Cloudflare R2

1. Go to **Cloudflare Dashboard → R2**
2. Create a bucket named `backoffice`
3. Go to **Manage R2 API Tokens** and create a token with **Object Read & Write**, applied to
   your bucket only (see [Storage](storage.md#cloudflare-r2); database backups get their own
   bucket and token, see [Backups](backup.md))
4. Note:
   - Account ID (visible in R2 overview URL: `dash.cloudflare.com/<account-id>/r2`)
   - Access Key ID
   - Secret Access Key

R2 endpoint format:
```
https://<account-id>.r2.cloudflarestorage.com
```

---

## 3. Environment Configuration

```bash
cd backoffice
cp .env.production.example .env.production
```

Edit `.env.production`:

```bash
# Database (Supabase)
DATABASE_URL=postgresql+asyncpg://postgres.[ref]:[password]@aws-0-[region].pooler.supabase.com:5432/postgres

# Storage (Cloudflare R2)
S3_ENDPOINT=https://<account-id>.r2.cloudflarestorage.com
S3_ACCESS_KEY=<r2-access-key-id>
S3_SECRET_KEY=<r2-secret-access-key>
S3_BUCKET=backoffice
S3_REGION=auto

# Auth
JWT_SECRET=<generate with: openssl rand -hex 32>

# App URL (used in setup links)
API_BASE_URL=https://backoffice.yourdomain.com

# CORS (comma-separated)
CORS_ORIGINS=https://backoffice.yourdomain.com
```

Keep `ENVIRONMENT=production` from the example file. Every setting and its default:
[Settings reference](self-hosting.md#settings-reference).

---

## 4. Server Setup

Run the setup script. This creates a Python virtualenv, installs dependencies, runs migrations, and installs a launchd service.

```bash
scripts/setup-production.sh
```

This script:
1. Creates `backend/.venv` and installs backend dependencies
2. Installs the `acct` CLI
3. Runs Alembic migrations against your production database
4. Installs a launchd service (`~/Library/LaunchAgents/com.backoffice.server.plist`) that auto-starts the server on login

This section and section 6 are two ways to run the server; use one. The launchd service
(macOS only) runs the backend alone on `127.0.0.1:8000`: no web app and no nginx, so
point the tunnel (section 5) at `http://localhost:8000` and use the CLI. For the web app,
skip this section and use Docker (section 6).

Before starting the launchd service:

- **Give it its settings.** The plist sets no environment variables, and the server reads
  `.env` from its working directory, `backend/`, not `.env.production`. Link the file:
  `ln -s ../.env.production backend/.env`. Without it the server starts with the
  development defaults and cannot reach your database.
- **Install the PDF libraries** WeasyPrint needs: `brew install pango`. Without them the
  server starts, but generating an invoice or payslip PDF fails.

### Manual service control

```bash
# Start
launchctl load ~/Library/LaunchAgents/com.backoffice.server.plist

# Stop
launchctl unload ~/Library/LaunchAgents/com.backoffice.server.plist

# Check status
launchctl list | grep backoffice
```

---

## 5. DNS — Cloudflare Tunnel

> **Finish the first run before the server is public.** Until the first administrator exists,
> anyone who can reach the server can start setup and create that administrator
> ([#62](https://github.com/BufferLine/backoffice/issues/62)). So run [section 8](#8-first-run)
> over `http://127.0.0.1:8080` (or your tailnet) *before* starting the tunnel.

Cloudflare Tunnel routes traffic from your domain to `localhost` without opening inbound firewall ports.

### Install cloudflared

```bash
# macOS
brew install cloudflared

# Or download from https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/
```

### Authenticate and create tunnel

```bash
cloudflared tunnel login
cloudflared tunnel create backoffice
```

This creates a tunnel credentials file at `~/.cloudflared/<tunnel-id>.json`.

### Configure tunnel

Create `~/.cloudflared/config.yml`:

```yaml
tunnel: <tunnel-id>
credentials-file: /Users/<you>/.cloudflared/<tunnel-id>.json

ingress:
  - hostname: backoffice.yourdomain.com
    service: http://localhost:8080
  - service: http_status:404
```

The production Docker Compose exposes Nginx on `127.0.0.1:8080` (configurable via `BACKOFFICE_PORT`).
With the launchd service (section 4) instead, use `service: http://localhost:8000`.

This config is for `cloudflared` running on the host (installed as a service below). The
`cloudflared` container in section 6 is the alternative; run one of them, not both.

### Create DNS record

```bash
cloudflared tunnel route dns backoffice backoffice.yourdomain.com
```

This creates a `CNAME` record in Cloudflare pointing to your tunnel.

### Start tunnel as service

```bash
sudo cloudflared service install
```

---

## 6. Docker Compose (Production)

The production compose file runs Backend + Frontend + Nginx + Cloudflare Tunnel as containers. The backend reads its settings from `.env.production`.

Pass `--env-file .env.production` on every command: Compose itself takes `BACKOFFICE_PORT`
and `CLOUDFLARED_CONFIG_DIR` only from that file (without the flag it reads `.env`, and
uses the defaults `8080` and `~/.cloudflared`).

```bash
# migrations: first install, and every update
docker compose --env-file .env.production -f docker-compose.production.yml run --rm backend alembic upgrade head

# with cloudflared on the host (section 5)
docker compose --env-file .env.production -f docker-compose.production.yml up -d backend frontend nginx

# or with the cloudflared container
docker compose --env-file .env.production -f docker-compose.production.yml up -d
```

Services:
- `backend` — FastAPI on port 8000 (internal)
- `frontend` — Next.js on port 3000 (internal)
- `nginx` — Reverse proxy on `127.0.0.1:8080`
- `cloudflared` — Tunnel to Cloudflare

The `cloudflared` service mounts `~/.cloudflared` (or the path set in `CLOUDFLARED_CONFIG_DIR`)
at `/etc/cloudflared` and runs `tunnel run backoffice`. Inside the container `localhost` is
the container itself and the host's paths do not exist, so its `config.yml` must point at
the nginx container and the mounted credentials:

```yaml
tunnel: <tunnel-id>
credentials-file: /etc/cloudflared/<tunnel-id>.json

ingress:
  - hostname: backoffice.yourdomain.com
    service: http://nginx:80
  - service: http_status:404
```

The web app calls the API on its own origin (`/api/...`, routed by nginx), so the frontend
needs no API URL. Adding Postgres or MinIO to this stack: [Database](database.md) and
[Storage](storage.md).

---

## 7. SSL

SSL is handled automatically by Cloudflare. Your server only serves HTTP to localhost; Cloudflare terminates TLS and proxies to your tunnel. No certificate management is needed.

---

## 8. First Run

After the server is running, and **before it is reachable from the internet** (see the note in
section 5), initialize the system from the server itself:

```bash
acct init --api-url http://127.0.0.1:8080
```

It prints a setup link on `API_BASE_URL`. Open it with the host replaced by
`http://127.0.0.1:8080` (keep `/setup?token=...`), and create the administrator. Only then start
the tunnel, and sign in from elsewhere with `acct login --api-url https://backoffice.yourdomain.com`.
Follow the [Onboarding guide](onboarding.md) for the rest.

---

## Backups

Set up daily, encrypted, off-site backups before you enter real data: [backup.md](backup.md).
`scripts/backup.sh` backs up, and `scripts/restore.sh` restores into an empty database. Use a
separate bucket and key for backups, not the app's `S3_ACCESS_KEY`.

---

## 9. Updating

```bash
scripts/update.sh --check    # the running release, the latest one, and how many migrations it adds
scripts/update.sh            # update to the latest release (or --to vX.Y.Z)
```

It stops the launchd service, backs up the database with `scripts/backup.sh` (if that fails,
nothing changes), checks out the release, installs, migrates and starts the service. If installing
or migrating fails, it goes back to the previous release. Details, and the release notes to read
first: [Upgrading](upgrading.md).

With Docker (section 6): [Updating the Docker stack](self-hosting.md#updating-the-docker-stack).

---

## Forgotten administrator password

A group administrator resets anyone else's password
(`acct company add-member CODE --email ... --reset-password`). If you forgot your own and there is
no other group administrator, set a new one on the server:

```bash
cd backend
.venv/bin/python -m app.reset_password you@example.com --env-file ../.env.production
```

With Docker, in the backend container (it has `DATABASE_URL` already):

```bash
docker compose --env-file .env.production -f docker-compose.production.yml exec backend python -m app.reset_password you@example.com
```

It asks for the new password, signs the account out everywhere, revokes its API tokens, and records
the reset in the audit log. Two-factor authentication stays on; add `--turn-off-2fa` if you also
lost your phone and recovery codes.

---

## 10. Monitoring and Logs

The launchd service (section 4) writes its logs to `./logs/` (`backoffice.log` and
`backoffice.error.log`). The containers log to Docker; read them with
`docker compose ... logs` (`./logs/` is mounted into the backend container, but the
server logs to stdout).

```bash
# Tail live logs
tail -f logs/backoffice.log

# Backend container logs
docker compose -f docker-compose.production.yml logs -f backend

# All services
docker compose -f docker-compose.production.yml logs -f
```

API health check:

```bash
curl https://backoffice.yourdomain.com/health
```
