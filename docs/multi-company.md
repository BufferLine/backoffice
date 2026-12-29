# Several companies in one system

One backoffice holds every company (legal entity) of a group. Each financial record
belongs to exactly one company; users log in once and work in the companies they are
members of. A group administrator adds companies at runtime, with no deployment change.

A system with one company works as before: nobody has to choose a company.

## Concepts

| Term | Meaning |
|------|---------|
| Company | A row in `companies`: `code` (e.g. `co3`, used by the CLI and API), `name`, `is_active`. Its profile, branding, GST and bank details stay in `company_settings`, one row per company. |
| Membership | A role a user holds in one company (`user_roles.company_id`). A user with no role in a company cannot see it at all. Roles and permissions themselves are shared definitions. |
| Group administrator | `users.is_group_admin`. Creates, renames and deactivates companies, and can give anyone (themselves included) a role in any company. It grants no data access by itself: reading a company's books still needs a role there. The first admin (setup) is one; on upgrade, every superadmin becomes one. |

## Choosing the company of a request

API: header `X-Company: <code or id>`.

- Header present: the user must be a member of that company, else 403
  `No access to company '...'` — the same answer whether it exists or not. A member whose
  company is inactive gets 403 `Company '...' is inactive: ...` instead.
- Header absent and the user belongs to one company: that company.
- Header absent and several companies: 400 listing the user's company codes.
- Inactive companies are left out of the automatic choice: someone in co1 and an inactive
  co2 gets co1 without a header, and needs one again once co2 is reactivated.

`GET /api/auth/me` returns `companies` (every membership, with roles), `company` (the one
this request acts for) and the permissions held there. Identity endpoints (login, tokens,
the `/api/companies` list) need no company; `/api/companies/current` does.

Web app: a user of several companies chooses one on Settings after signing in; the choice
belongs to the browser tab (two tabs can act for two companies) and a badge shows it. The
web app has no screens for companies, members or passwords: use the CLI or API for those.

CLI, in order of precedence: `acct --company CODE ...`, `ACCT_COMPANY`, the profile's
default from `acct company use CODE`, else the server's choice (your only company). When a
company was chosen, every change prints `[company: CODE]` on stderr.

```bash
acct company list                       # your companies and roles (* = chosen)
acct company current                    # the company commands act for now
acct --company co3 invoice list         # one command (--company goes right after acct)
acct company use co3                    # default for this profile (acct company use --clear)
acct company create --code co9 --name "Foundation Nine Ltd" --uen 2026123A   # group admin
acct company update co9 --inactive     # no one can act for it; --active to reopen
acct company update bufferline-pte-ltd --code co1   # change the code (memberships and tokens keep working;
                                                    # profiles, ACCT_COMPANY and scripts naming the old code need the new one)
acct company add-member co9 --email new@example.com --role accountant --name "New Hire"  # creates the user
acct company add-member co9 --email cfo@example.com --role accountant --existing # their own account, from another company
```

Creating a company makes you its superadmin, so you then belong to several companies:
commands without `--company` stop working for your password login (`acct company
create` says so); API tokens keep their company filter. Run `acct company use <your usual company>` to keep the
old behaviour.

Inside a company, its admins manage that company's people (`acct --company CODE user ...`,
API `/api/users`), and only those:

```bash
acct user list                                   # members here and their roles
acct user invite --email new@x.com --name "New" --role accountant   # a new user joins with a role
acct user grant --email a@x.com --role viewer    # another role here
acct user revoke --email a@x.com                 # leaves this company (all roles here)
```

- A new user a company admin invites always joins with a role (group administrators may
  create one without, and add the role later). Someone who already has an account (in another
  company, or in none) is added by a group administrator (`acct company add-member`);
  others get 409 for their email and 404 for their id. A 409 does tell a company admin that
  the email has an account somewhere in the group; it says nothing about where or what.
- Accounts are shared, and whoever creates one sets its password. So adding an existing
  account to another company is an explicit choice: `add-member` answers 409 with the
  companies the account belongs to, and the group admin either adds it as it is
  (`--existing`: it is this person's own account) or sets a new password first
  (`--reset-password --password ...`, which also reactivates it). Otherwise an admin of one
  company could register a colleague's email first and sign in as them once they are added
  elsewhere. For the same reason an account left in no company (its last role removed) is
  deactivated, unless it is a group administrator's, and emails are compared ignoring case
  (one account per email).
- A password reset by a group admin (`--reset-password`; without `--role` for someone who is
  already a member), a password change (`acct auth change-password`), or deactivating an
  account signs it out everywhere: older access and refresh tokens and all of its API tokens
  stop working. A reset is audited in each of the account's companies, with whether it
  reactivated the account. Group admins change their own password with
  `change-password`, not a reset; one who forgot it, with no other group admin to ask, sets a new
  one [on the server](server-setup.md#forgotten-administrator-password). Anyone given an account someone else created should change
  its password first (`acct auth change-password` or `POST /api/auth/password`; the web app
  has no screen for it yet).
- A user's account (name, active) is shared by every company they work for: changing it
  for someone who also works elsewhere, or for a group administrator, needs a group
  administrator, and the change is audited in each of their companies. To take someone out
  of one company, remove their roles there. To move someone, add them to the new company
  first, then remove them from the old one: an account left in no company is deactivated.

### API tokens

Users issue their own API tokens, and every token carries a company filter: the companies
it may act for, chosen when it is made.

```bash
acct auth create-token --name co1-agent --company co1              # one company
acct auth create-token --name ops --company co1 --company co3      # several
acct auth list-tokens                                              # each token's companies
```

- A user of one company never names it: the token gets that company.
- A request with a token reaches a company only if it is in the token's filter **and** the
  user still belongs to it, so removing someone's role stops their tokens at once. With one
  such company no `X-Company` is needed (even if the user belongs to more); with several,
  choose per request, as with a password login. Any other company: 403.
- Tokens are for company work. Managing tokens (create, list, revoke) and anything only a
  group administrator may do (companies, members of other companies, shared accounts) needs
  a password login: a group admin's token has no group authority, and a leaked token cannot
  mint a replacement that would outlive its revocation.
- On upgrade, existing tokens get the original company as their filter.

## Isolation: how one company's data stays out of another

Enforced by Postgres, not only by the API code (`backend/app/tenancy.py`):

1. Every company-scoped table has `company_id NOT NULL` and a row level security policy
   `company_id = current_setting('app.company_id')`, for reads and writes.
2. Every ORM transaction starts with `SET LOCAL ROLE backoffice_tenant` (no superuser, no
   BYPASSRLS), so the policies apply even though the app logs in as the schema owner, and
   sets `app.company_id` from the request's chosen company. Both are re-applied at the start
   of every transaction, so commits inside a request and transaction-mode poolers
   (pgbouncer, Supabase) keep the context.
3. With no company chosen, `app.company_id` is empty and matches no row: a missing filter or
   a missing company returns nothing instead of everything.
4. New rows get the session's company (`before_flush`, plus a column default); creating a
   company-scoped row with no company raises an error; the policy rejects a row for another
   company.
5. Composite foreign keys `(company_id, x_id) -> parent(company_id, id)` stop a row of one
   company from pointing at a row of another (FK checks do not go through RLS).
6. Unique business keys are per company: invoice and payslip numbers, idempotency keys, payment
   reference numbers and tx hashes, bank statement row ids, integration event ids, export
   pack versions. The same on-chain transfer can be recorded by both companies it moves
   between.
7. After every alembic run that applies a migration, `alembic/env.py` re-applies all of
   this to every table with a `company_id` column, so a new company table is protected even if its migration
   forgets. `tests/test_migrated_schema.py` checks the migrated schema (not `create_all`)
   for policies and for business keys that are not per company.
8. Shared tables are listed in `GLOBAL_TABLES` (users, roles, permissions, memberships,
   currencies, companies, tokens). A test fails if a new table is neither company-scoped nor
   listed there.

To work across companies in code, use one database session per company
(`set_company_context(session, company_id)` once, before the first query).

### Database role

The migration creates the role `backoffice_tenant` (`NOLOGIN NOSUPERUSER NOBYPASSRLS`),
grants it table privileges (and default privileges for future tables), and lets the user
that runs migrations `SET ROLE` to it (on Postgres 16+ with the `SET` option, which a
non-superuser creator does not get by default). That user therefore needs `CREATEROLE`
(a superuser, or `postgres` on Supabase, has it). The app connects with `DATABASE_URL`; if
that is a different user from the one running migrations, it needs the same grant. If your
database users cannot create roles, have an administrator run once, before upgrading:

```sql
CREATE ROLE backoffice_tenant NOLOGIN NOSUPERUSER NOBYPASSRLS;
GRANT backoffice_tenant TO <app_user>;                 -- Postgres 15 and older
GRANT backoffice_tenant TO <app_user> WITH SET TRUE;   -- Postgres 16+
```

The role is cluster-wide. If several backoffice databases share one Postgres cluster, any
database user holding the role can use it in all of them, so keep other users out of each
database: `REVOKE CONNECT ON DATABASE <db> FROM PUBLIC;` and grant `CONNECT` to its own
app user only.

### Restoring a backup

`scripts/restore.sh` does all of this ([backup.md](backup.md#restore)). By hand:

A dump holds the policies and grants but not the role, which is cluster-wide. Restored onto
a server where `backoffice_tenant` does not exist yet, they are dropped (with "role does
not exist" errors that `pg_restore` reports and then ignores), and the app refuses to start:
"Company isolation is missing for: ...". So:

1. Create the role first (the SQL above, or `pg_dumpall --roles-only` from the old server),
   then restore with `pg_restore --exit-on-error`, as a database user with the same name
   as on the old server (the dump sets that user as owner of every table).
2. Restoring as a differently named user: `pg_restore --no-owner --no-privileges`, then
   re-apply isolation with `alembic -x resecure=1 upgrade head` (as that user).
3. If a restore already went through without the role: run the same
   `alembic -x resecure=1 upgrade head`; it creates the role too when the user has
   `CREATEROLE` (otherwise create it first with the SQL above). It also runs after every
   alembic run that applies a migration.

The app checks at startup that every company table has its policy and that the role holds
its grants, and refuses to start otherwise, naming the fix.

## Integrations

Provider credentials (`AIRWALLEX_*`, `ASPIRE_*`, `COINBASE_*`, ...) are one set per server.
They belong to the company named by `INTEGRATIONS_COMPANY` (a code); unset, to the first
company created (on an upgraded system, the original one). They never move to another
company: adding companies leaves them where they are, and if their company is deactivated,
syncs, webhooks, connection tests and payment links stop rather than land in another
company's books. Other companies see their providers as not configured.
Per-company credentials are a planned follow-up. Live FX quotes (market rates, no company
data) are still fetched with the server's Airwallex credentials for any company.

## Upgrading

### An existing single-company system

Stop the server, back up the database, then upgrade (`scripts/update.sh` stops the service
before migrating; with Docker, `docker compose stop backend` first): a running server holds locks the migration needs (it gives up after 30s
rather than queue every request), and old code cannot write to the migrated schema.

`alembic upgrade head` (or `scripts/update.sh`) turns it into a group with one company:

- creates the company from `company_settings.legal_name` (code: the name in lowercase with
  `-`, e.g. `bufferline-pte-ltd`; `main` if there is no name),
- stamps every existing row with it, makes every existing role assignment a membership of
  it, and makes every superadmin a group administrator,
- adds the policies, composite keys and per-company unique keys.

Nothing changes for its users: they belong to one company, so no command needs
`--company`. Before adding companies, you may want a shorter code:
`acct company update bufferline-pte-ltd --code co1` (update `INTEGRATIONS_COMPANY` if it names
the old code). Its integrations keep working when companies are added. Back up the database
first; the downgrade works only while there is one company.

### The per-entity deployments (one backend + database per entity)

Those instances are not migrated: redeploy one system and recreate the entities in it.

Your CLI's default profile is probably still logged in to one of the old servers, so use
a new profile for the new one (`acct` refuses to point a logged-in profile at another
server without `--replace`).

1. Deploy one backend (one systemd unit, one socket, one `tailscale serve` port) with a
   new, empty database and run `alembic upgrade head`.
2. Initialise it and create the admin account in one step (this also logs you in):
   `acct --profile group init --company-name "<first entity>" --company-code co1
   --admin-email you@example.com --api-url https://<new server>`.
   Use `export ACCT_PROFILE=group` for the steps below.
3. For each further entity: `acct company create --code coN --name "..." --uen ...`.
4. Add the finance staff, only to the entities each person may see:
   `acct company add-member coN --email ... --role accountant --name "..."` (creates the
   user the first time; later companies: `--existing` instead of `--name`).
5. Re-enter each entity's settings, accounts and opening balances with
   `acct --company coN ...`; import bank statements per company.
6. Agents: give each its own account with the smallest role it needs, e.g.
   `acct company add-member co3 --email agent-co3@example.com --role accountant --name "co3 agent"`.
   Log in as it (`acct --profile agent-co3 login`), change its password
   (`acct --profile agent-co3 auth change-password`), create its token there
   (`acct --profile agent-co3 auth create-token --name co3-agent --company co3`), and
   `acct login --token` it in the agent's own profile. A token you create as yourself
   acts with your roles (superadmin), not the agent's.
7. Stop and remove the old `backoffice@coN` units, their databases and their CLI profiles
   once checked.
