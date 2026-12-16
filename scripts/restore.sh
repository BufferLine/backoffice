#!/usr/bin/env bash
# Restores a backup made by scripts/backup.sh into an EMPTY database, then re-applies company
# isolation (the backoffice_tenant role, grants and row level security policies), which a dump
# cannot carry. Guide: docs/backup.md
#
#   scripts/restore.sh FILE                   a local dump (.dump, or .dump.age)
#   scripts/restore.sh s3://BUCKET/KEY        download it first, with the BACKUP_S3_* keys
#   scripts/restore.sh --list [s3://BUCKET/PREFIX]   list the uploaded backups
#
# Options: --env-file FILE (default .env.backup), --yes (don't ask before restoring)
# Settings:
#   RESTORE_DATABASE_URL   where to restore. Default: BACKUP_DATABASE_URL, then DATABASE_URL
#   BACKUP_AGE_IDENTITY    the age private key file, for an encrypted (.age) dump
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
. "$SCRIPT_DIR/lib/backup-common.sh"

env_file=$PROJECT_DIR/.env.backup source='' yes='' list=''
while [ $# -gt 0 ]; do
  case $1 in
    --env-file) env_file=${2:?--env-file needs a file}; shift 2 ;;
    --yes) yes=1; shift ;;
    --list) list=1; shift; [ $# -gt 0 ] && [ "${1#-}" = "$1" ] && { source=$1; shift; } ;;
    -h | --help) sed -n '2,14p' "$0"; exit 0 ;;
    -*) echo "unknown option: $1 (see --help)" >&2; exit 2 ;;
    *) [ -z "$source" ] || die "one backup at a time"; source=$1; shift ;;
  esac
done
if [ -r "$env_file" ]; then read_env "$env_file"
elif [ "$env_file" != "$PROJECT_DIR/.env.backup" ]; then die "no such file: $env_file"; fi

if [ -n "$list" ]; then
  case $source in
    s3://*) rest=${source#s3://}; BACKUP_S3_BUCKET=${rest%%/*} s3 list "$( [ "$rest" = "${rest#*/}" ] || echo "${rest#*/}")" ;;
    *) s3 list "${source:-$(s3_prefix)}" ;;
  esac
  exit 0
fi
[ -n "$source" ] || die "which backup? scripts/restore.sh FILE (see --help)"

database_url "${RESTORE_DATABASE_URL:-${BACKUP_DATABASE_URL:-}}"   # sets DB_URL, DB_URL_APP; exports PGPASSWORD
pg=$(find_pg_bin)
umask 077
# The decrypted dump and the SQL made from it go here: next to the backups, not in a RAM-backed /tmp.
work=$(mktemp -d "${BACKUP_DIR:-${TMPDIR:-/tmp}}/restore.XXXXXX" 2>/dev/null || mktemp -d)
trap 'rm -rf "$work"' EXIT

file=$source
case $source in
  s3://*)
    file=$work/$(basename "$source")
    rest=${source#s3://}
    log "downloading $source"
    BACKUP_S3_BUCKET=${rest%%/*} s3 get "${rest#*/}" "$file" ;;
esac
[ -f "$file" ] || die "no such file: $file"

if [ "${file%.age}" != "$file" ]; then
  : "${BACKUP_AGE_IDENTITY:?the dump is encrypted: set BACKUP_AGE_IDENTITY to the age private key file}"
  age=$(command -v age) || die "age is not installed"
  "$age" --decrypt --identity "$BACKUP_AGE_IDENTITY" --output "$work/restore.dump" "$file"
  file=$work/restore.dump
fi
"$pg/pg_restore" --list "$file" > "$work/contents" || die "not a pg_dump custom-format file: $file"

psql_q() { "$pg/psql" -X -At -v ON_ERROR_STOP=1 -d "$DB_URL" "$@"; }

# Only into an empty database: restoring over live data would mix two ledgers.
tables=$(psql_q -c "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")
[ "$tables" = 0 ] || die "the target database already has $tables tables in public. Restore into an empty one:
       createdb <name>, then RESTORE_DATABASE_URL=postgresql://<user>@<host>:5432/<name>"

# Company isolation needs the user to be able to SET ROLE backoffice_tenant, a cluster-wide role
# that a dump can't carry. The dump's policies name it, so it must exist before the restore.
# Checked before anything is restored, so a missing grant doesn't leave a half-usable database.
pg16=$(psql_q -c "SELECT current_setting('server_version_num')::int >= 160000")
state=$(psql_q -F' ' -c "SELECT quote_ident(current_user),
  CASE WHEN NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'backoffice_tenant')
         THEN CASE WHEN (SELECT rolsuper OR rolcreaterole FROM pg_roles WHERE rolname = current_user)
                   THEN 'will-create' ELSE 'missing' END
       WHEN pg_has_role(current_user, 'backoffice_tenant', CASE WHEN '$pg16'::boolean THEN 'SET' ELSE 'MEMBER' END)
         THEN 'ok'
       ELSE 'not-granted' END") || die "can't check the database user's roles"
read -r user role_state <<<"$state"
with_set=''; [ "$pg16" = t ] && with_set=' WITH SET TRUE'
case $role_state in
  ok | will-create) ;;
  missing) die "the role backoffice_tenant does not exist and $user may not create roles. Have an administrator run:
       CREATE ROLE backoffice_tenant NOLOGIN NOSUPERUSER NOBYPASSRLS;
       GRANT backoffice_tenant TO $user$with_set;" ;;
  *) die "the role backoffice_tenant exists, but $user can't use it. Have an administrator run:
       GRANT backoffice_tenant TO $user$with_set;" ;;
esac

target=$(printf '%s' "$DB_URL" | sed -E 's#\?.*##')
echo "Restore $(basename "$source") ($(grep -c 'TABLE DATA' "$work/contents") tables) into $target"
if [ -z "$yes" ]; then
  read -r -p "Continue? [y/N] " answer
  case $answer in y | Y | yes) ;; *) echo "Nothing restored."; exit 1 ;; esac
fi

if [ "$role_state" = will-create ]; then
  # On Postgres 16+ a creator without superuser gets only ADMIN on the new role, so grant SET too.
  psql_q -q -c "CREATE ROLE backoffice_tenant NOLOGIN NOSUPERUSER NOBYPASSRLS" -c "GRANT backoffice_tenant TO CURRENT_USER$with_set"
  log "created the role backoffice_tenant"
fi

# The empty database already has the public schema; everything else is created by its new owner,
# the user in the URL. Grants are left out here and re-applied below.
grep -v -E '^[0-9]+; [0-9]+ [0-9]+ (SCHEMA - public|COMMENT - SCHEMA public) ' "$work/contents" > "$work/items"
# The whole dump becomes SQL first (pg_restore's own exit status says if it read all of it), then
# runs in one transaction: a failure leaves the database empty, not half-restored. pg_dump 17+
# writes `SET transaction_timeout`, which a Postgres 16 server rejects; it only resets a session
# setting, so it is dropped.
"$pg/pg_restore" --no-owner --no-privileges --use-list="$work/items" --file="$work/restore.sql" "$file"
sed -i.orig '/^SET transaction_timeout = 0;$/d' "$work/restore.sql" && rm -f "$work/restore.sql.orig"
rm -f "$work/restore.dump"
"$pg/psql" -X -q -v ON_ERROR_STOP=1 --single-transaction -d "$DB_URL" -f "$work/restore.sql" >/dev/null
log "restored the data"

# Company isolation: grants the role the tables and re-creates the policies. The app refuses to
# start without it. If this fails, the data is in; rerun just this step (it is idempotent).
if ! (cd "$PROJECT_DIR/backend" && DATABASE_URL=$DB_URL_APP "$PROJECT_DIR/backend/.venv/bin/alembic" -x resecure=1 upgrade head); then
  die "the data is restored, but company isolation is not re-applied yet. Fix the error above, then
       run only this step: cd backend && DATABASE_URL=<this database> .venv/bin/alembic -x resecure=1 upgrade head"
fi

"$pg/psql" -X -d "$DB_URL" -c "SELECT
  (SELECT version_num FROM alembic_version) AS schema_version,
  (SELECT count(*) FROM companies) AS companies,
  (SELECT count(*) FROM journal_entries) AS journal_entries,
  (SELECT count(*) FROM invoices) AS invoices,
  (SELECT count(*) FROM payroll_runs) AS payroll_runs"
echo "Restored. Point DATABASE_URL at this database and start the app; it checks isolation at startup."
