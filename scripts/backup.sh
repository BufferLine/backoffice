#!/usr/bin/env bash
# Backs up the database: a pg_dump of the public schema, encrypted with age when
# BACKUP_AGE_RECIPIENT is set, kept in BACKUP_DIR, and uploaded to S3-compatible storage
# (Cloudflare R2, AWS S3, ...) when BACKUP_S3_BUCKET is set. Guide: docs/backup.md
#
#   scripts/backup.sh                    settings from .env.backup, if it exists
#   scripts/backup.sh --env-file FILE    settings from FILE
#
# Settings (all optional; see .env.backup.example):
#   BACKUP_DATABASE_URL     database to dump. Default: DATABASE_URL (environment, then .env.production)
#   BACKUP_DIR              where dumps are kept. Default: backups/ in this checkout
#   BACKUP_KEEP_LOCAL_DAYS  local dumps older than this are deleted. Default: 14
#   BACKUP_AGE_RECIPIENT    age public key (age1...) to encrypt to. Without it the dump is not encrypted,
#                           and is not uploaded unless BACKUP_ALLOW_UNENCRYPTED=1
#   BACKUP_S3_BUCKET, BACKUP_S3_ENDPOINT, BACKUP_S3_ACCESS_KEY, BACKUP_S3_SECRET_KEY,
#   BACKUP_S3_REGION (auto), BACKUP_S3_PREFIX (backoffice/)
#   PG_BIN                  folder with pg_dump, if it isn't found on its own
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
. "$SCRIPT_DIR/lib/backup-common.sh"

env_file=$PROJECT_DIR/.env.backup
while [ $# -gt 0 ]; do
  case $1 in
    --env-file) env_file=${2:?--env-file needs a file}; shift 2 ;;
    -h | --help) sed -n '2,18p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1 (see --help)" >&2; exit 2 ;;
  esac
done
if [ -r "$env_file" ]; then read_env "$env_file"
elif [ "$env_file" != "$PROJECT_DIR/.env.backup" ]; then die "no such file: $env_file"; fi

database_url "${BACKUP_DATABASE_URL:-}"   # sets DB_URL, exports PGPASSWORD
pg=$(find_pg_bin)
dir=${BACKUP_DIR:-$PROJECT_DIR/backups}
keep=${BACKUP_KEEP_LOCAL_DAYS:-14}
stamp=$(date -u +%Y%m%dT%H%M%SZ)
name=backoffice-$stamp.dump

if [ -z "${BACKUP_AGE_RECIPIENT:-}" ] && [ -n "${BACKUP_S3_BUCKET:-}" ] && [ "${BACKUP_ALLOW_UNENCRYPTED:-}" != 1 ]; then
  die "refusing to upload an unencrypted dump of the ledger: set BACKUP_AGE_RECIPIENT (docs/backup.md),
       or BACKUP_ALLOW_UNENCRYPTED=1 if the bucket is encrypted some other way"
fi

[ -z "${BACKUP_S3_BUCKET:-}" ] || s3_check

umask 077
mkdir -p "$dir"
partial=''
trap '[ -z "$partial" ] || rm -f "$partial"' EXIT

# The dump never touches the disk unencrypted when a recipient is set.
if [ -n "${BACKUP_AGE_RECIPIENT:-}" ]; then
  age=$(command -v age) || die "BACKUP_AGE_RECIPIENT is set but age is not installed (brew install age / apt install age)"
  name=$name.age partial=$dir/$name.partial
  "$pg/pg_dump" --format=custom --schema=public --dbname="$DB_URL" | "$age" --recipient "$BACKUP_AGE_RECIPIENT" --output "$partial"
else
  log "warning: BACKUP_AGE_RECIPIENT is not set, so this dump is not encrypted"
  partial=$dir/$name.partial
  "$pg/pg_dump" --format=custom --schema=public --dbname="$DB_URL" --file="$partial"
  "$pg/pg_restore" --list "$partial" >/dev/null || die "the dump does not read back"
fi
mv "$partial" "$dir/$name"
partial=''
log "dumped $dir/$name ($(wc -c < "$dir/$name" | tr -d ' ') bytes)"

if [ -n "${BACKUP_S3_BUCKET:-}" ]; then
  prefix=$(s3_prefix)
  s3 put "$dir/$name" "${prefix}daily/$name"
  log "uploaded s3://$BACKUP_S3_BUCKET/${prefix}daily/$name"
  # The first successful backup of each month is kept under monthly/ (the lifecycle rule expires
  # only daily/), so a month is kept even when the run on the 1st failed.
  if ! s3 exists "${prefix}monthly/backoffice-$(date -u +%Y%m)"; then
    s3 put "$dir/$name" "${prefix}monthly/$name"
    log "uploaded s3://$BACKUP_S3_BUCKET/${prefix}monthly/$name (this month's copy)"
  fi
fi

find "$dir" -maxdepth 1 -name 'backoffice-*.dump*' ! -name '*.partial' -mtime +"$keep" -print -delete \
  | sed 's/^/deleted old local dump /'
printf '%s %s\n' "$(date -u +%FT%TZ)" "$name" > "$dir/last-success"
