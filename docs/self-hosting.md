# Choosing a setup

Running the backoffice for your own company means running five pieces and choosing where
each one lives:

| Piece | What it is | Options |
|-------|-----------|---------|
| Backend | FastAPI server, port 8000 | Docker container, or a native service (launchd on macOS) |
| Web app | Next.js, port 3000, behind nginx | Docker container (no native script) |
| Database | PostgreSQL 15+ | [Docker, Homebrew, apt, Supabase, Neon, AWS RDS](database.md) |
| File storage | S3-compatible bucket | [MinIO, Cloudflare R2, AWS S3](storage.md) |
| Network | how your devices reach it | [Tailscale](tailscale.md) (private) or [Cloudflare Tunnel](server-setup.md) (public) |

You work with it through the `acct` CLI on your own computer
([CLI guide](cli-guide.md)) and the web app in a browser.

## Two setups that work

### A. One private box (recommended for one company)

A Mac mini or Linux machine in your office or home, reachable only from your devices
through Tailscale. Nothing is exposed to the internet; no domain needed.

- **Runtime**: the Docker stack `docker-compose.production.yml` (backend, web app, nginx on
  `127.0.0.1:8080`).
- **Database**: Postgres in the same Docker stack ([Database, Docker](database.md#docker-in-the-production-stack)),
  or Homebrew/apt Postgres on the machine.
- **Storage**: MinIO in the same stack for no cloud at all ([Storage, MinIO](storage.md#minio-no-cloud)),
  or an R2 bucket so files are off the machine.
- **Network**: [Tailscale](tailscale.md) with `tailscale serve`.
- **Backups**: to a bucket elsewhere ([Backups](backup.md)). With everything on one disk,
  this is what saves you when the disk dies.

Steps: [Server setup](server-setup.md) sections 3 and 6 (skip 1, 2, 4, 5 and 7, and start
only `backend frontend nginx`, not the `cloudflared` container), then
[Database](database.md), [Storage](storage.md), [Tailscale](tailscale.md),
[Onboarding](onboarding.md).

### B. Public behind Cloudflare Tunnel

Reachable at your own domain from anywhere, with managed database and storage. More
accounts, less hardware to look after.

- **Runtime**: the Docker stack, or the native launchd service (API only).
- **Database**: [Supabase](database.md#supabase) (or Neon, RDS).
- **Storage**: [Cloudflare R2](storage.md#cloudflare-r2).
- **Network**: Cloudflare Tunnel to your domain. Consider Cloudflare Access in front of
  it, so only your people reach the login page.

Steps: [Server setup](server-setup.md), then [Onboarding](onboarding.md).

Mixing is fine: e.g. setup A with Supabase instead of a local Postgres. Pick Tailscale
or Cloudflare Tunnel, not both ([why](tailscale.md#tailscale-or-cloudflare-tunnel)).

## Docker or native

| | Docker stack | Native service |
|---|---|---|
| Runs | backend + web app + nginx | backend only (CLI and API; no web app) |
| Platforms | macOS (Docker Desktop), Linux | macOS (`scripts/setup-production.sh` installs a launchd agent) |
| Migrations | `docker compose ... run --rm backend alembic upgrade head` | `alembic upgrade head` in `backend/.venv` |
| Updates | [below](#updating-the-docker-stack) | `scripts/update.sh` (macOS) |
| PDF libraries | in the image | install yourself: `brew install pango` (macOS) |

Choose one. Running both against one database means two servers (and, with
`ENABLE_SYNC_SCHEDULER=true`, two schedulers).

The backend container gets its settings from `.env.production` (`env_file:` in the compose
file), plus whatever `docker-compose.selfhost.yml` sets under `environment:`. The compose file's own
`${...}` values (`BACKOFFICE_PORT`, `CLOUDFLARED_CONFIG_DIR`, and the passwords in
`docker-compose.selfhost.yml`) come only from the file named by `--env-file` (else `.env`), so run every
command as `docker compose --env-file .env.production -f docker-compose.production.yml ...`.

The native service reads its settings from `backend/.env` (the server reads `.env` in its
working directory, `backend/`), not from `.env.production`; see
[Server setup](server-setup.md), section 4.

On Linux without Docker there is no install script. A systemd unit for the backend,
after `python3 -m venv backend/.venv && backend/.venv/bin/pip install -e backend` and
`ln -s ../.env.production backend/.env` (install the WeasyPrint libraries the
[backend Dockerfile](https://github.com/BufferLine/backoffice/blob/main/backend/Dockerfile)
lists with apt):

```ini
# /etc/systemd/system/backoffice.service
[Unit]
Description=Backoffice API
After=network-online.target
Wants=network-online.target

[Service]
User=backoffice
WorkingDirectory=/opt/backoffice/backend
ExecStart=/opt/backoffice/backend/.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
Restart=always

[Install]
WantedBy=multi-user.target
```

## Settings reference

All server settings, from `backend/app/config.py`. Unset settings take the default.

| Setting | Default | Notes |
|---------|---------|-------|
| `ENVIRONMENT` | `development` | Set `production` on a server: the server then refuses to start with a `JWT_SECRET` under 32 characters or equal to a known default, sends HSTS, and turns off prepared statement caching (for poolers). |
| `DATABASE_URL` | `postgresql+asyncpg://backoffice:backoffice@localhost:5432/backoffice` | [Database](database.md) |
| `S3_ENDPOINT` | `http://localhost:9000` | [Storage](storage.md) |
| `S3_ACCESS_KEY` | `minioadmin` | |
| `S3_SECRET_KEY` | `minioadmin` | |
| `S3_BUCKET` | `backoffice` | |
| `S3_REGION` | `auto` | |
| `FILE_MAX_SIZE_BYTES` | `10485760` | 10 MB |
| `JWT_SECRET` | `change-me-in-production` | `openssl rand -hex 32`. Replace the placeholder in `.env.production.example` (`generate-a-random-64-char-string-here`): it is long enough to pass the production check, so the server would start with it. Changing the secret signs everyone out. |
| `JWT_ACCESS_TOKEN_EXPIRE_MINUTES` | `60` | |
| `JWT_REFRESH_TOKEN_EXPIRE_DAYS` | `7` | |
| `API_BASE_URL` | `http://localhost:8000` | The address people open (the web app's origin); setup links are `API_BASE_URL/setup?token=...`. |
| `WEB_BASE_URL` | `API_BASE_URL` | Only if the web app has another origin than `API_BASE_URL` (local development: `http://localhost:3000`). Setup and `acct login` links use it. |
| `CORS_ORIGINS` | `http://localhost:3000` | Comma-separated origins allowed to call the API from a browser. With nginx, the same as `API_BASE_URL`. |
| `API_HOST`, `API_PORT` | `0.0.0.0`, `8000` | Not used by the server: the address comes from the `uvicorn` command (`0.0.0.0:8000` in the Docker image, `127.0.0.1:8000` in the launchd agent). |
| `ENABLE_SYNC_SCHEDULER` | `false` | Background syncs of bank and payment integrations ([Integrations](integrations.md)). |
| `INTEGRATIONS_COMPANY` | unset | Company code that owns the integration credentials ([Several companies](multi-company.md#integrations)). |
| `AIRWALLEX_*`, `ASPIRE_*`, `COINBASE_*`, `STRIPE_*`, `WISE_API_TOKEN`, `ETHERSCAN_API_KEY`, `ONCHAIN_*` | unset / public endpoints | [Integrations](integrations.md) |
| `FEEDBACK_UPSTREAM_URL` | `https://feedback.bufferline.org/v1/feedback` | Where `acct feedback send` delivers (only when an operator sends and confirms). Empty turns it off. [Operator feedback](feedback.md) |
| `FEEDBACK_INSTALL_ID` | derived from `JWT_SECRET` | A UUID identifying this installation to the feedback inbox. |
| `SUPERADMIN_EMAIL`, `SUPERADMIN_PASSWORD` | unset | Legacy, not used; the first admin is created by `acct init`. |

Read by Docker Compose, not the server (with `--env-file .env.production`):

| Variable | Default | Notes |
|----------|---------|-------|
| `BACKOFFICE_PORT` | `8080` | Host port of nginx, always on `127.0.0.1`. |
| `CLOUDFLARED_CONFIG_DIR` | `~/.cloudflared` | Mounted into the `cloudflared` container. |

The web app has one setting, `NEXT_PUBLIC_API_URL`, which Next.js fixes when the image is
built. The frontend Dockerfile does not pass it to the build, so it is unset, which means
the API is on the web app's own origin, behind nginx: what every setup here wants. Setting
it under `environment:` in a compose file changes nothing (that is run time); a separate
API origin would need a build argument in `frontend/Dockerfile`.

## Updating the Docker stack

`scripts/update.sh` drives the launchd service, not Docker (an automated Docker update is
[#64](https://github.com/BufferLine/backoffice/issues/64)). Update to a release
([Upgrading](upgrading.md); read its notes first):

```bash
dc() { docker compose --env-file .env.production \
  -f docker-compose.production.yml -f docker-compose.selfhost.yml "$@"; }   # drop the second -f if you have no such file

git fetch --tags origin && git checkout v0.3.0                    # the release
BACKOFFICE_COMMIT=$(git rev-parse HEAD) dc build                   # new images; `up -d` alone keeps the old ones
dc stop backend                                                    # no writes after the backup; the migration needs its locks
scripts/backup.sh --env-file .env.backup                           # Backups (backup.md); stop here if it fails
dc run --rm backend alembic upgrade head
dc up -d backend frontend nginx                                    # add cloudflared if you run the tunnel container
```

If the migration fails it changes nothing: check out the previous release, `dc build`, and
`dc up -d` again.

## After it runs

- First steps: [Onboarding](onboarding.md)
- Backups and restores: [Backups](backup.md)
- Updating: [Docker](#updating-the-docker-stack), the launchd service ([Server setup](server-setup.md), section 9), and [Upgrading](upgrading.md)
- More than one company in one system: [Several companies](multi-company.md)
