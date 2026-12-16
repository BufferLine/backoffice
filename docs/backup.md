# Backups

The ledger is a company's accounting record. Singapore requires it to be kept for 5 years. Back it up
every day, keep a copy away from the server, and test a restore before you need one.

`scripts/backup.sh` dumps the database, encrypts the dump and uploads it. `scripts/restore.sh`
puts a dump back into an empty database and re-applies company isolation.
`scripts/update.sh` takes a backup before every migration.

## What a backup holds

| Where it lives | In the backup? | How to keep it safe |
|---|---|---|
| The database: ledger, invoices, payroll, users, settings, audit log | Yes. The `public` schema, as a `pg_dump` custom-format archive | This guide |
| Files: generated PDFs, receipts, statements (`S3_BUCKET`) | No | Your storage provider: turn on object versioning (AWS S3), or make sure nothing but the app writes to or deletes from that bucket (R2) |
| Secrets: `.env.production` (`JWT_SECRET`, provider keys) | No | Your password manager. Without the same `JWT_SECRET`, everyone signs in again; nothing else is lost |

If you use a hosted database (Supabase, RDS, Neon), it has its own backups too. Keep this one
anyway: it is yours, it outlives the provider account, and it restores onto any Postgres.

## Set it up

You need the PostgreSQL client tools (`pg_dump`, `pg_restore` and `psql`) at the server's major
version or newer: `brew install postgresql@17` or `apt install postgresql-client-17`. You also
need [age](https://age-encryption.org) for encryption: `brew install age` or `apt install age`.

### 1. An encryption key

On your own computer, not the server:

```bash
age-keygen -o backoffice-backup.agekey
```

It prints the public key (`age1...`). The server only needs that public key, so it can encrypt
but never decrypt. Keep `backoffice-backup.agekey` in your password manager and delete it from
the disk. Without this key no backup can be restored, so keep two copies.

### 2. Somewhere off the server

Create a bucket that holds nothing but backups, and a key that can reach only that bucket.

- **Cloudflare R2:**
  - Create a bucket, e.g. `backoffice-backups`.
  - Go to **Manage R2 API Tokens** and create a token with **Object Read & Write**, limited to
    that bucket.
  - Use the token's *Access Key ID* and *Secret Access Key*; its *Token value* is not needed.
  - The endpoint is `https://<account-id>.r2.cloudflarestorage.com`.
- **AWS S3:**
  - Create a bucket.
  - Create an IAM user whose policy allows `s3:PutObject`, `s3:GetObject` and `s3:ListBucket`
    on that bucket only.
  - Leave `BACKUP_S3_ENDPOINT` empty and set `BACKUP_S3_REGION` to the bucket's region.

**Use a separate key, not the app's `S3_ACCESS_KEY`.** The app's key sits in `.env.production`,
which the running app reads. A bug in the app or a leak of its settings would then expose the
backups too. The backup key lives only in `.env.backup`, which the app never reads.

A separate key doesn't help against someone who takes over the server itself: they can read
`.env.backup` too, and a key that can write can also overwrite or delete. Against that (ransomware
being the common case), make the bucket refuse deletes for a while:
- R2: **Settings → Bucket lock rules**, e.g. 35 days for `backoffice/daily/` and for
  `backoffice/monthly/`.
- S3: Object Lock in compliance mode, or versioning with no `s3:DeleteObjectVersion` for the
  backup user.

To keep backups from piling up, add a lifecycle rule that deletes objects under `backoffice/daily/`
after 35 days (R2: the bucket's **Settings → Object lifecycle rules**; S3: **Management →
Lifecycle rules**). The first successful backup of each month is also copied to
`backoffice/monthly/`, and those are kept until you delete them. The rule matches a prefix, not a
pattern.

### 3. `.env.backup`

```bash
cp .env.backup.example .env.backup && chmod 600 .env.backup
```

Fill it in. Every setting is described in `.env.backup.example`.
- **The database** defaults to `DATABASE_URL` from `.env.production`.
- **Transaction poolers:** `pg_dump` changes session settings, and through a transaction pooler
  they leak into other clients' connections.
  - Supabase's pooler on port `6543` is switched to its session mode on `5432` automatically.
  - Any other port-`6543` URL is refused: set `BACKUP_DATABASE_URL` to a direct or session-mode
    connection.
- **The password** is passed to the Postgres tools through the environment, never on their
  command line.
- **Unencrypted dumps** are never uploaded unless you set `BACKUP_ALLOW_UNENCRYPTED=1`.

### 4. Run it once, then every day

```bash
scripts/backup.sh
```

It prints where the dump went. `backups/last-success` holds the time of the last successful run;
check it, or alert on it. Then schedule it.

**macOS (launchd).** Write `~/Library/LaunchAgents/com.backoffice.backup.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.backoffice.backup</string>
  <key>ProgramArguments</key>
  <array><string>/path/to/backoffice/scripts/backup.sh</string></array>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>/opt/homebrew/bin:/usr/bin:/bin</string></dict>
  <key>StartCalendarInterval</key>
  <dict><key>Hour</key><integer>3</integer><key>Minute</key><integer>20</integer></dict>
  <key>StandardOutPath</key><string>/path/to/backoffice/logs/backup.log</string>
  <key>StandardErrorPath</key><string>/path/to/backoffice/logs/backup.log</string>
</dict>
</plist>
```

Load it with `launchctl load ~/Library/LaunchAgents/com.backoffice.backup.plist`. A LaunchAgent
runs only while you are logged in. On a server that must back up with nobody logged in, put it in
`/Library/LaunchDaemons` with a `UserName` key.

**Linux (cron).** Run `crontab -e` and add:

```bash
mkdir -p /path/to/backoffice/logs
```
```cron
20 3 * * * /path/to/backoffice/scripts/backup.sh >> /path/to/backoffice/logs/backup.log 2>&1
```

## Restore

Restore into an **empty** database. `scripts/restore.sh` refuses one that already has tables, so
a restore can't mix two ledgers.

```bash
scripts/restore.sh --list                                   # uploaded backups, as s3:// paths
createdb -O <app_user> backoffice_restored                  # an empty database
```

Put the target and the key file in `.env.backup` (not on the command line, where the password
would land in your shell history):

```bash
RESTORE_DATABASE_URL=postgresql://<app_user>:<password>@<host>:5432/backoffice_restored
BACKUP_AGE_IDENTITY=/path/to/backoffice-backup.agekey
```

```bash
scripts/restore.sh s3://backoffice-backups/backoffice/daily/backoffice-20270131T032000Z.dump.age
```

Delete the private key file from the server when you're done.

A local file works too: `scripts/restore.sh backups/backoffice-....dump.age`. It runs these steps:

1. It decrypts the dump into a temporary folder that is removed afterwards (under `BACKUP_DIR`
   when set, so a large dump doesn't fill a RAM-backed `/tmp`), and checks that it reads.
2. It checks that the database user can use the `backoffice_tenant` role, which company isolation
   needs (see [multi-company.md](multi-company.md#database-role)).
   - The role is cluster-wide, so it is not in the dump.
   - If it is missing and the user may create roles, the script creates it.
   - Otherwise the script stops before restoring anything and prints the SQL for an
     administrator to run.
3. It turns the whole dump into SQL first, then runs it in one transaction. A damaged dump or a
   failed statement leaves the database empty.
4. It re-applies company isolation (`alembic -x resecure=1 upgrade head`) and shows a few row counts.
   If only this step fails, the data is in: fix the cause and rerun that command alone.

Then point `DATABASE_URL` at the restored database and start the app. At startup it checks that
every company table is isolated, and refuses to run if one isn't.

Restore with the same database user that the app connects as. It becomes the owner of every table.

**Test a restore** every few months, and after changing the backup setup: restore the latest
backup into a scratch database and compare a few numbers with the live system (trial balance,
number of journal entries).

## Before an upgrade

`scripts/update.sh` does these steps in order:
1. Stops the service.
2. Runs `scripts/backup.sh`.
3. Pulls, installs, migrates and starts the new version.

If the backup fails, it starts the old version again and changes nothing. Without `.env.backup`,
it still writes an unencrypted dump to `backups/` (readable only by you).
`SKIP_BACKUP=1 scripts/update.sh` skips the backup; do that only if you have just taken one.
