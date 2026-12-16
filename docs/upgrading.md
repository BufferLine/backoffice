# Upgrading

Releases are tagged `vX.Y.Z` on GitHub ([releases](https://github.com/BufferLine/backoffice/releases));
each has notes that list its new database migrations and breaking changes first. Update to releases,
not to `main`, and read the notes and the section for the release below before you update.

## What runs now

```bash
acct version
```

shows the CLI's release and the server's: version, commit, and whether the server's database has
migrations that haven't run. The server answers the same at `GET /api/version`.

## Update the server (native install)

```bash
scripts/update.sh --check          # what runs, what the latest release is, how many migrations it adds
scripts/update.sh                  # update to the latest release
scripts/update.sh --to v0.3.0      # or to a given release
```

It stops the service, backs up the database with `scripts/backup.sh` ([Backups](backup.md); it needs
`pg_dump`), checks out the release, installs, migrates, starts the service and checks
`http://127.0.0.1:8000/health` (`HEALTH_URL` to change it).

- If the backup fails, nothing changes and the service starts again.
- If installing or migrating fails, the code goes back to what ran before and the service starts
  again. A failed migration changes nothing: an update's migrations run in one transaction.
- If the new release is migrated but doesn't answer, nothing is rolled back (the old code may not
  work with the migrated database). Restore the backup from step 2 with `scripts/restore.sh` and
  check out the previous release, or fix forward.
- It refuses to go back to an older release, and to update a checkout with local changes. Going
  back means restoring the backup taken before the update.

**Installed before v0.2.0?** Your `scripts/update.sh` is an older one that follows `main`. Read
[v0.2.0](#v020) below, then:

```bash
git fetch --tags origin && git show v0.2.0:scripts/update.sh > scripts/update-to-v0.2.0.sh \
  && bash scripts/update-to-v0.2.0.sh --to v0.2.0; rm -f scripts/update-to-v0.2.0.sh
```

That runs v0.2.0's script: it stops the service, backs up with `scripts/backup.sh` (if your
checkout has none, it stops there with nothing changed: back up by hand and add `SKIP_BACKUP=1`),
checks out v0.2.0, installs, migrates and starts it. From then on `scripts/update.sh` updates to
releases.

## Update the server (Docker)

Check out the release, build, stop the backend, back up, migrate, start:
[Updating the Docker stack](self-hosting.md#updating-the-docker-stack).

## Update the CLI

```bash
acct update --check     # is there a newer release, and what's in it
acct update             # install it (pipx, uv tool or pip, the way acct was installed)
```

`acct update` never changes the server. Keep the CLI on the server's minor release: every command
warns once when they differ, and `acct update --to vX.Y.Z` installs a given one.

# Release notes by version

Steps a release needs beyond `scripts/update.sh`, newest first.

## v0.3.0

`scripts/update.sh --to v0.3.0` is enough for most installations. Two migrations add the
`device_logins` table (browser login for `acct login`) and two-factor columns on `users`
(nobody's 2FA is on until they turn it on in Settings).

- **New setting `WEB_BASE_URL`** (optional): the web app's address, for the links `acct login` and
  setup print. It defaults to `API_BASE_URL`, which is right when one address serves both (the
  usual reverse-proxy setup). Set it if the web app has its own address, or `acct login` links
  will point at the API. See [Self-hosting](self-hosting.md).
- **CLI:** `acct update`. Older CLIs still log in with `acct login --email`; browser login needs 0.3.0.

## v0.2.0

The first tagged release. An installation from before it runs some earlier commit of `main`; these
sections cover what changed since then. Every upgrade: back up first.

### Several companies (multi-company)

**Breaking changes (API)**: a user who belongs to several companies must send
`X-Company` (CLI: `--company`); access tokens no longer embed permissions; `/api/users`
lists the current company's members only; `/api/changelog` needs the read permission of the
record type; creating, listing and revoking API tokens needs a password login (not an API
token); `POST /api/users/invite` needs `role_id` unless the caller is a group administrator,
and creates only new users; an existing account is added to a company by a group
administrator (`POST /api/companies/{code}/members` with `existing` or `reset_password`);
emails are matched ignoring case, and the migration stops (changing nothing) if two
accounts' emails differ only in case: it lists them, so you can merge or rename one first.
A password reset or change signs the account out everywhere (`POST /api/auth/password`,
`acct auth change-password`); existing sessions survive the upgrade itself. Day-to-day
work in a system with one company is unchanged: nobody has to choose a company.

Stop the server and back up the database, then run `alembic upgrade head` and start the
new version (`scripts/update.sh` does the backup, stop, migrate, start). The existing data becomes the group's first company, and
superadmins become group administrators. The database user running the migration needs
`CREATEROLE` (see [multi-company.md](multi-company.md#database-role)). Integration
credentials stay with the first company unless `INTEGRATIONS_COMPANY` names another. Full
details, and how to replace one-deployment-per-entity setups:
[multi-company.md](multi-company.md#upgrading).

### Payment allocations and loans

**Breaking changes**: None. Fully backward compatible.

#### What changed

- **New table: `loans`** — Track shareholder loans, director loans, bank loans with principal, interest rate, maturity, and repayment status.
- **New table: `payment_allocations`** — Many-to-many relationship between payments and documents (invoices, expenses, loans, payroll). Enables partial payments, split payments, and loan repayment tracking.
- **New API endpoints**: 7 loan endpoints (`/api/loans/*`), 3 allocation endpoints (`/api/payments/*/allocate`, `/api/payments/*/allocations`, `/api/payments/allocations/*`).
- **New permissions**: `loan:read`, `loan:write` — automatically seeded on server startup.

#### How payments work now

Previously, each `Payment` was linked to exactly one document via `related_entity_type` + `related_entity_id` (1:1). This still works and is unchanged.

The new `PaymentAllocation` table adds many-to-many support:

```
Payment $10,000 (from client)
  ├─ Allocation → Invoice A: $6,000
  └─ Allocation → Invoice B: $4,000

Loan $60,000 (shareholder loan)
  ├─ Allocation → Drawdown payment: $60,000
  ├─ Allocation → Repayment month 1: $5,000
  └─ Allocation → Repayment month 2: $5,000
  Outstanding = $50,000
```

#### Upgrade steps

`scripts/update.sh` does steps 1–5 (above). By hand:

##### 1. Back up your database

```bash
pg_dump -h localhost -U backoffice backoffice > backup_before_v020.sql
```

##### 2. Check out the release

```bash
git fetch --tags origin && git checkout v0.2.0
```

##### 3. Install new dependencies

```bash
cd backend
source .venv/bin/activate
pip install -e "."
```

No new Python packages are required for this release.

##### 4. Run the migration

```bash
cd backend
source .venv/bin/activate
alembic upgrade head
```

This migration:
1. Creates the `loans` table
2. Creates the `payment_allocations` table with indexes
3. **Automatically migrates existing payment data**: All payments with `related_entity_type` and `related_entity_id` are copied into `payment_allocations` so outstanding balance calculations work immediately

##### 5. Restart the server

```bash
# Development
scripts/dev.sh

# Production (Docker)
docker compose restart backend
```

On startup, the new `loan:read` and `loan:write` permissions are automatically seeded.

##### 6. Verify

```bash
# Check migration applied
curl http://localhost:8000/health

# Check loans endpoint is available
curl -H "Authorization: Bearer $TOKEN" http://localhost:8000/api/loans
# Should return: {"items": [], "total": 0}

# Check existing payment allocations migrated
curl -H "Authorization: Bearer $TOKEN" http://localhost:8000/api/payments/$PAYMENT_ID/allocations
# Should return existing payment linkages as allocations
```

#### Deprecation notice

`Payment.related_entity_type` and `Payment.related_entity_id` are **soft-deprecated**. They continue to work but new code should use `PaymentAllocation` for linking payments to documents. These fields will be removed in a future version.

#### Rollback

If you need to roll back:

```bash
cd backend
alembic downgrade a1b2c3d4e5f6
```

This drops the `payment_allocations` and `loans` tables. Existing payment data (in `related_entity_type/id`) is unaffected.
