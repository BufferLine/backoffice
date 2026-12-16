# Database

The backoffice stores everything except uploaded files in one PostgreSQL database. This page
covers choosing a Postgres, creating the database user, and the exact `DATABASE_URL` for
each option. For which option fits your setup, see [Choosing a setup](self-hosting.md).

## Requirements

- **PostgreSQL 15 or newer.** CI and the Docker files use Postgres 16; 17 also works. Older
  versions fail during migrations: the schema uses `ON DELETE SET NULL (column)`, which
  arrived in Postgres 15.
- **It must be PostgreSQL.** Company isolation is enforced by Postgres row level security
  and `SET LOCAL ROLE` ([how it works](multi-company.md#isolation-how-one-companys-data-stays-out-of-another)).
  MySQL, SQLite and other databases are not supported.
- **A database user that owns the schema** and can create roles (`CREATEROLE`), or a
  `backoffice_tenant` role an administrator created for it. See [The database user](#the-database-user).

## DATABASE_URL

One setting, read by both the server and the migrations (`backend/alembic/env.py` uses it
and ignores the URL in `alembic.ini`):

```bash
DATABASE_URL=postgresql+asyncpg://USER:PASSWORD@HOST:PORT/DBNAME
```

- **Driver prefix**: always `postgresql+asyncpg://`. Providers hand out `postgresql://` or
  `postgres://`; change the prefix.
- **TLS**: the driver is asyncpg, which spells it `ssl=`, not `sslmode=`. Use
  `?ssl=require` (or `verify-full`). A URL with `sslmode=...` fails with
  `connect() got an unexpected keyword argument 'sslmode'`, and so does
  `channel_binding=...` (remove it from Neon URLs). Without `ssl=`, asyncpg tries TLS
  first and falls back to an unencrypted connection.
- **Password**: percent-encode `@ : / ? # %` in it (`@` is `%40`). The setup and update
  scripts also `source` `.env.production` in bash, so avoid `$`, quotes and spaces too. A
  hex password avoids all of this: `openssl rand -hex 24`.
- **Poolers**: when the URL contains `pooler.supabase.com`, or `ENVIRONMENT=production`,
  the app turns off asyncpg's prepared statement cache (`statement_cache_size=0`,
  `backend/app/database.py` and `backend/alembic/env.py`), so transaction-mode poolers
  (PgBouncer, Supabase port 6543, Neon `-pooler` hosts) work. The app sets its role and
  company with `SET LOCAL` inside each transaction, which is safe behind such a pooler.
  When you connect through a transaction pooler yourself, never run a plain `SET`: it
  stays on a pooled server connection that other clients then get. Use
  `BEGIN; SET LOCAL ...; ...; COMMIT;` (for a read-only look: `BEGIN READ ONLY; ...; COMMIT;`).

Where to put it: `.env.production` in the repository root for the production setups
([Server setup](server-setup.md)), `.env` for development.

## The database user

The user in `DATABASE_URL` runs the migrations, so it owns the tables. The first migration
that adds company isolation creates the role `backoffice_tenant`
(`NOLOGIN NOSUPERUSER NOBYPASSRLS`) and grants the user the right to `SET ROLE` to it; every
request then runs as that role, so row level security applies even though the app logs in
as the owner. That needs one of:

1. **The user has `CREATEROLE`** (or is a superuser). Nothing else to do; on Postgres 16+
   the migration also grants itself the `SET` option it needs.
2. **An administrator creates the role once**, before the first `alembic upgrade head`:

   ```sql
   CREATE ROLE backoffice_tenant NOLOGIN NOSUPERUSER NOBYPASSRLS;
   GRANT backoffice_tenant TO backoffice;                 -- Postgres 15
   GRANT backoffice_tenant TO backoffice WITH SET TRUE;   -- Postgres 16 and newer
   ```

   (`backoffice` is the user in `DATABASE_URL`.)

Without either, the migration stops with `permission denied to create role` or
`permission denied to grant role "backoffice_tenant"`, and nothing is changed.

`backoffice_tenant` exists once per Postgres cluster. If several backoffice databases share
a cluster, keep each database's users out of the others:

```sql
REVOKE CONNECT ON DATABASE backoffice FROM PUBLIC;
GRANT CONNECT ON DATABASE backoffice TO backoffice;
```

More: [multi-company.md, Database role](multi-company.md#database-role).

## Options

| Option | Good for | `CREATEROLE` |
|--------|----------|--------------|
| [Docker in the production stack](#docker-in-the-production-stack) | one box, nothing to install but Docker | yes (container superuser) |
| [Docker as a standalone container](#docker-as-a-standalone-container) | the native (non-Docker) backend | yes |
| [Homebrew (macOS)](#homebrew-macos) | a Mac mini running the native backend | you grant it |
| [Debian and Ubuntu (apt)](#debian-and-ubuntu-apt) | a Linux box running the native backend | you grant it |
| [Supabase](#supabase) | managed, free tier, IPv4 pooler | `postgres` has it |
| [Neon](#neon) | managed, serverless | Console-created roles have it |
| [AWS RDS](#aws-rds) | managed, in your AWS account | the master user has it |

### Docker in the production stack

`docker-compose.production.yml` has no database. Add one with a second compose file next
to it, `docker-compose.selfhost.yml`. It is your file, not part of the repository (`git pull`
leaves it alone). Do not call it `docker-compose.override.yml`: plain `docker compose`
loads that name automatically, so the development scripts (`scripts/dev.sh`) would pick it
up too.

```yaml
# docker-compose.selfhost.yml
services:
  db:
    image: postgres:16-alpine
    environment:
      POSTGRES_DB: backoffice
      POSTGRES_USER: backoffice
      POSTGRES_PASSWORD: ${DB_PASSWORD:?set DB_PASSWORD in .env.production}
    volumes:
      - pgdata:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U backoffice"]
      interval: 5s
      timeout: 5s
      retries: 5
    restart: always

  backend:
    environment:
      DATABASE_URL: postgresql+asyncpg://backoffice:${DB_PASSWORD}@db:5432/backoffice
    depends_on:
      db:
        condition: service_healthy

volumes:
  pgdata:
```

In `.env.production` set `DB_PASSWORD` (e.g. `openssl rand -hex 24`). The `DATABASE_URL`
above takes precedence over the one in `.env.production`. The database publishes no port:
only the other containers reach it, as `db:5432`.

Compose reads `${...}` values only from the file named by `--env-file` (else `.env`), and
uses the second file only when it is named with `-f`, so always run:

```bash
docker compose --env-file .env.production \
  -f docker-compose.production.yml -f docker-compose.selfhost.yml up -d

# migrations (first install and every update), inside the backend image
docker compose --env-file .env.production \
  -f docker-compose.production.yml -f docker-compose.selfhost.yml \
  run --rm backend alembic upgrade head
```

The container's user is a superuser, so it can create `backoffice_tenant`. The data lives
in the `pgdata` Docker volume; back it up ([Backups](backup.md)).

Do not use `docker-compose.yml` for this. It is the development stack: it publishes Postgres,
MinIO and the API on every network interface, with development passwords.

### Docker as a standalone container

For the native backend (launchd or systemd, see [Server setup](server-setup.md)), run
Postgres in a container that only this machine can reach:

```bash
docker run -d --name backoffice-db --restart unless-stopped \
  -e POSTGRES_DB=backoffice -e POSTGRES_USER=backoffice \
  -e POSTGRES_PASSWORD="$(openssl rand -hex 24 | tee db-password.txt)" \
  -p 127.0.0.1:5432:5432 \
  -v backoffice-pgdata:/var/lib/postgresql/data \
  postgres:16-alpine
```

```bash
DATABASE_URL=postgresql+asyncpg://backoffice:<password from db-password.txt>@127.0.0.1:5432/backoffice
```

Move the password into your password manager and delete `db-password.txt`. Port 5432 must
be free: the development stack (`scripts/dev.sh`) uses it too, so pick another host port
(`-p 127.0.0.1:5433:5432` and `:5433` in the URL) if both run on one machine. Keep the
`postgres:16` tag: the `postgres:18` image stores data under a different path.

### Homebrew (macOS)

```bash
brew install postgresql@16
brew services start postgresql@16
export PATH="$(brew --prefix postgresql@16)/bin:$PATH"   # postgresql@16 is keg-only

# Homebrew's superuser is your macOS user, connected over the local socket
psql postgres -c "CREATE ROLE backoffice LOGIN CREATEROLE PASSWORD '<password>';"
psql postgres -c "CREATE DATABASE backoffice OWNER backoffice;"
psql postgres -c "REVOKE CONNECT ON DATABASE backoffice FROM PUBLIC;"
psql postgres -c "GRANT CONNECT ON DATABASE backoffice TO backoffice;"
```

```bash
DATABASE_URL=postgresql+asyncpg://backoffice:<password>@localhost:5432/backoffice
```

Homebrew's Postgres listens on localhost only. Its cluster is created with `trust`
authentication, so any local user can connect as any role without a password; on a shared
Mac, change `trust` to `scram-sha-256` in
`$(brew --prefix)/var/postgresql@16/pg_hba.conf` and run `brew services restart postgresql@16`.

To skip `CREATEROLE`, create the role as yourself instead (the superuser):

```bash
psql postgres -c "CREATE ROLE backoffice LOGIN PASSWORD '<password>';"
psql postgres -c "CREATE DATABASE backoffice OWNER backoffice;"
psql postgres -c "CREATE ROLE backoffice_tenant NOLOGIN NOSUPERUSER NOBYPASSRLS;"
psql postgres -c "GRANT backoffice_tenant TO backoffice WITH SET TRUE;"
```

### Debian and Ubuntu (apt)

Ubuntu 24.04 ships Postgres 16, Debian 12 ships 15, Debian 13 ships 17; all work.
(Ubuntu 22.04 ships 14, which is too old: use the [PostgreSQL apt
repository](https://www.postgresql.org/download/linux/ubuntu/) for a newer one.)

```bash
sudo apt install postgresql
sudo -u postgres psql -c "CREATE ROLE backoffice LOGIN CREATEROLE PASSWORD '<password>';"
sudo -u postgres psql -c "CREATE DATABASE backoffice OWNER backoffice;"
sudo -u postgres psql -c "REVOKE CONNECT ON DATABASE backoffice FROM PUBLIC;"
sudo -u postgres psql -c "GRANT CONNECT ON DATABASE backoffice TO backoffice;"
```

```bash
DATABASE_URL=postgresql+asyncpg://backoffice:<password>@localhost:5432/backoffice
```

Debian's Postgres listens on localhost only and asks for a password on TCP connections,
which is what the app uses. To skip `CREATEROLE`, use the second block of the Homebrew
section with `sudo -u postgres psql` (on Debian 12 / Postgres 15, drop `WITH SET TRUE`).

The backend in a Docker container cannot reach `localhost` on the host. If you run the
Docker stack, prefer [Postgres in the same stack](#docker-in-the-production-stack). (On
macOS Docker Desktop the host is `host.docker.internal`; on Linux that name needs
`extra_hosts: ["host.docker.internal:host-gateway"]` on the backend service, plus
`listen_addresses` and a `pg_hba.conf` line for the Docker network.)

### Supabase

1. Create a project. In the dashboard, open **Connect** and copy a **pooler** connection
   string (the direct `db.<ref>.supabase.co` host is IPv6-only unless you buy the IPv4
   add-on). The pooler host is `aws-<n>-<region>.pooler.supabase.com`; copy it, do not
   guess the number.
2. Change the prefix to `postgresql+asyncpg://`:

   ```bash
   # transaction pooler (port 6543): the app, recommended
   DATABASE_URL=postgresql+asyncpg://postgres.<project-ref>:<password>@aws-<n>-<region>.pooler.supabase.com:6543/postgres
   # session pooler (port 5432): also works, one server connection per client connection
   DATABASE_URL=postgresql+asyncpg://postgres.<project-ref>:<password>@aws-<n>-<region>.pooler.supabase.com:5432/postgres
   ```

   The user is `postgres.<project-ref>` on the pooler (plain `postgres` on the direct host).
   Both pooler hosts contain `pooler.supabase.com`, so the app turns off prepared
   statement caching by itself.
3. Supabase's `postgres` user has `CREATEROLE`; migrations create `backoffice_tenant`
   themselves.

Supabase also publishes the `public` schema through its Data API (PostgREST). Every
backoffice table has row level security on, with policies only for `backoffice_tenant`, so
Supabase's `anon` and `authenticated` roles see no rows; the app does not use the Data API,
so you can also turn it off in the project's API settings.

### Neon

1. Create a project and a database. Roles created in the Neon Console have `CREATEROLE`
   (through `neon_superuser`).
2. Copy the connection string, change the prefix, and replace `sslmode=require&channel_binding=require`
   with `ssl=require`:

   ```bash
   # pooled (PgBouncer, transaction mode)
   DATABASE_URL=postgresql+asyncpg://<role>:<password>@ep-<id>-pooler.<region>.aws.neon.tech/<db>?ssl=require
   # direct: drop "-pooler" from the host
   DATABASE_URL=postgresql+asyncpg://<role>:<password>@ep-<id>.<region>.aws.neon.tech/<db>?ssl=require
   ```

3. Set `ENVIRONMENT=production` (you will anyway in production): the URL has no
   `pooler.supabase.com`, and that setting is what turns off prepared statement caching.

### AWS RDS

1. Create an RDS for PostgreSQL instance (15 or newer). Keep it private (no public access)
   unless the backoffice server is outside the VPC, and allow port 5432 from that server
   only in its security group.
2. Connect once as the master user and create the database and app user:

   ```sql
   CREATE ROLE backoffice LOGIN CREATEROLE PASSWORD '<password>';
   CREATE DATABASE backoffice OWNER backoffice;
   REVOKE CONNECT ON DATABASE backoffice FROM PUBLIC;
   GRANT CONNECT ON DATABASE backoffice TO backoffice;
   ```

   (The master user belongs to `rds_superuser` and has `CREATEROLE`, so it can also be the
   app user, but a dedicated owner is easier to rotate.)
3. RDS requires TLS by default on Postgres 15 and newer:

   ```bash
   DATABASE_URL=postgresql+asyncpg://backoffice:<password>@<instance>.<id>.<region>.rds.amazonaws.com:5432/backoffice?ssl=require
   ```

   `ssl=verify-full` also checks the certificate, but needs the RDS CA bundle in the
   system's trust store.

## Check it

```bash
# native backend
cd backend && source .venv/bin/activate
set -a; source ../.env.production; set +a
alembic upgrade head
psql "postgresql://USER:PASSWORD@HOST:PORT/DBNAME" \
  -c "SELECT pg_has_role(current_user, 'backoffice_tenant', 'SET');"   # t (Postgres 16+)
```

(`psql` takes the URL without `+asyncpg`, and spells TLS `sslmode=require`.) `source`
fails on a placeholder left in `.env.production`, such as `<account-id>`: replace them all
first, as `scripts/setup-production.sh` and `scripts/update.sh` source the file the same way. With Docker,
run the migration as shown in [Docker in the production stack](#docker-in-the-production-stack).

At startup the server checks that every company table has its row level security policy
and refuses to start otherwise, with `Company isolation is missing for: ...` and the
command that fixes it. After restoring a backup onto a new server, see
[multi-company.md, Restoring a backup](multi-company.md#restoring-a-backup) and
[Backups](backup.md).
