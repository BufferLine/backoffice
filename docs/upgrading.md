# Upgrading

Every upgrade: back up first. `scripts/update.sh` now stops the service, runs
`scripts/backup.sh`, and only then pulls and migrates; if the backup fails, nothing changes. So it
needs the PostgreSQL client tools (`pg_dump`, [backup.md](backup.md)). A backup restores with
`scripts/restore.sh`. The update that brings in these scripts still runs the old `update.sh`,
which takes no backup, so back up by hand before that one (`pg_dump`, below).

## Several companies (multi-company)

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

## v0.2.0 — Payment Allocations & Loans

**Breaking changes**: None. Fully backward compatible.

### What changed

- **New table: `loans`** — Track shareholder loans, director loans, bank loans with principal, interest rate, maturity, and repayment status.
- **New table: `payment_allocations`** — Many-to-many relationship between payments and documents (invoices, expenses, loans, payroll). Enables partial payments, split payments, and loan repayment tracking.
- **New API endpoints**: 7 loan endpoints (`/api/loans/*`), 3 allocation endpoints (`/api/payments/*/allocate`, `/api/payments/*/allocations`, `/api/payments/allocations/*`).
- **New permissions**: `loan:read`, `loan:write` — automatically seeded on server startup.

### How payments work now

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

### Upgrade steps

#### 1. Back up your database

```bash
pg_dump -h localhost -U backoffice backoffice > backup_before_v020.sql
```

#### 2. Pull the latest code

```bash
git pull origin main
```

#### 3. Install new dependencies

```bash
cd backend
source .venv/bin/activate
pip install -e "."
```

No new Python packages are required for this release.

#### 4. Run the migration

```bash
cd backend
source .venv/bin/activate
alembic upgrade head
```

This migration:
1. Creates the `loans` table
2. Creates the `payment_allocations` table with indexes
3. **Automatically migrates existing payment data**: All payments with `related_entity_type` and `related_entity_id` are copied into `payment_allocations` so outstanding balance calculations work immediately

#### 5. Restart the server

```bash
# Development
scripts/dev.sh

# Production (Docker)
docker compose restart backend
```

On startup, the new `loan:read` and `loan:write` permissions are automatically seeded.

#### 6. Verify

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

### Deprecation notice

`Payment.related_entity_type` and `Payment.related_entity_id` are **soft-deprecated**. They continue to work but new code should use `PaymentAllocation` for linking payments to documents. These fields will be removed in a future version.

### Rollback

If you need to roll back:

```bash
cd backend
alembic downgrade a1b2c3d4e5f6
```

This drops the `payment_allocations` and `loans` tables. Existing payment data (in `related_entity_type/id`) is unaffected.
