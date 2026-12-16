# shellcheck shell=bash
# Shared by scripts/backup.sh and scripts/restore.sh. Source it; it does nothing on its own.
# Expects PROJECT_DIR.

log() { echo "$(date '+%F %T') $*" >&2; }
die() { echo "error: $*" >&2; exit 1; }

# read_env <file>: KEY=value lines, exported as they are (no shell expansion, so values may hold
# $ and quotes). A variable already set in the environment wins over the file. Surrounding quotes,
# trailing whitespace and CR are dropped; a line starting with # is a comment (not inline #).
read_env() {
  local line key val perm
  perm=''
  if [ -f "$1" ]; then perm=$(stat -f %Lp "$1" 2>/dev/null || stat -c %a "$1" 2>/dev/null || true); fi
  case $perm in '' | 600 | 400) ;; *) log "warning: $1 is mode $perm; it holds keys, so: chmod 600 $1" ;; esac
  while IFS= read -r line || [ -n "$line" ]; do
    line=${line%$'\r'}
    line=${line#"${line%%[![:space:]]*}"}
    case $line in '' | '#'*) continue ;; esac
    key=${line%%=*} val=${line#*=}
    val=${val%"${val##*[![:space:]]}"}
    case $val in \"*\" | \'*\') val=${val:1:${#val}-2} ;; esac
    case $val in '~/'*) val=$HOME/${val#'~/'} ;; esac
    [ -n "${!key+set}" ] && continue
    export "$key=$val"
  done < "$1"
}

# database_url [url]: sets DB_URL, a libpq URL without the password, and exports PGPASSWORD,
# so the password never appears in process arguments (visible to other users on Linux). Also
# sets DB_URL_APP, the same database as the app (SQLAlchemy + asyncpg) spells it, password included.
# Falls back to DATABASE_URL, then to DATABASE_URL in .env.production.
database_url() {
  local url=${1:-${DATABASE_URL:-}}
  if [ -z "$url" ] && [ -f "$PROJECT_DIR/.env.production" ]; then
    url=$(grep -E '^DATABASE_URL=' "$PROJECT_DIR/.env.production" | tail -1 | cut -d= -f2-)
    url=${url%\"} url=${url#\"} url=${url%\'} url=${url#\'}
  fi
  [ -n "$url" ] || die "no database: set BACKUP_DATABASE_URL or DATABASE_URL"
  # pg_dump and pg_restore change session settings. Through a transaction pooler those settings
  # leak into other clients' connections. Supabase's pooler also serves session mode on 5432,
  # so its 6543 is switched; any other 6543 is refused.
  case $url in
    *.pooler.supabase.com:6543/* | *.pooler.supabase.com:6543 | *.pooler.supabase.com:6543\?*)
      url=${url/.pooler.supabase.com:6543/.pooler.supabase.com:5432}
      log "using the Supabase pooler's session mode (port 5432) instead of transaction mode (6543)" ;;
    *:6543/* | *:6543 | *:6543\?* | *pgbouncer=true*)
      die "this URL goes through a transaction pooler (port 6543). Set BACKUP_DATABASE_URL to a
       direct or session-mode connection" ;;
  esac
  local split
  split=$(URL="$url" "$(any_python)" -c '
import os, urllib.parse as u
p = u.urlsplit(os.environ["URL"])   # postgresql://, postgresql+asyncpg:// or postgres://
q = u.parse_qsl(p.query, keep_blank_values=True)
host = p.hostname or ""
if ":" in host: host = "[" + host + "]"
port = f":{p.port}" if p.port else ""
user = u.quote(u.unquote(p.username), safe="") if p.username else ""
def url(scheme, auth, query):
    return f"{scheme}://{auth}{host}{port}{p.path}" + (f"?{u.urlencode(query)}" if query else "")
print(u.unquote(p.password or ""))
# libpq spells it sslmode=, asyncpg ssl=
print(url("postgresql", user + "@" if user else "", [("sslmode" if k == "ssl" else k, v) for k, v in q]))
auth = user + (":" + u.quote(u.unquote(p.password), safe="") if p.password else "") + "@" if user else ""
print(url("postgresql+asyncpg", auth, [("ssl" if k == "sslmode" else k, v) for k, v in q]))
') || die "can't read the database URL"
  PGPASSWORD=${split%%$'\n'*}
  split=${split#*$'\n'}
  DB_URL=${split%%$'\n'*}
  DB_URL_APP=${split#*$'\n'}
  [ -n "$PGPASSWORD" ] && export PGPASSWORD || unset PGPASSWORD
}

# find_pg_bin: the folder with pg_dump, pg_restore and psql, the newest found. Homebrew's
# postgresql@N is not on PATH. They must be the server's major version or newer.
find_pg_bin() {
  local d v best='' bestv=0
  for d in "${PG_BIN:-}" /opt/homebrew/opt/postgresql@*/bin /usr/local/opt/postgresql@*/bin \
           /usr/lib/postgresql/*/bin "$(dirname "$(command -v pg_dump 2>/dev/null || echo /nonexistent/x)")"; do
    [ -n "$d" ] && [ -x "$d/pg_dump" ] || continue
    [ -n "${PG_BIN:-}" ] && [ "$d" = "$PG_BIN" ] && { printf '%s\n' "$d"; return; }
    v=$("$d/pg_dump" --version | sed -E 's/.* ([0-9]+)[.0-9]*.*/\1/')
    [ "$v" -gt "$bestv" ] 2>/dev/null && { best=$d bestv=$v; }
  done
  [ -n "$best" ] || die "pg_dump not found: install PostgreSQL client tools (the server's major version or newer), or set PG_BIN"
  printf '%s\n' "$best"
}

any_python() { command -v python3 || die "python3 not found"; }

# The backend's virtualenv has boto3.
backup_python() {
  if [ -x "$PROJECT_DIR/backend/.venv/bin/python" ]; then echo "$PROJECT_DIR/backend/.venv/bin/python"
  else any_python; fi
}

# s3_check: the BACKUP_S3_* settings are complete (before any work is done).
s3_check() {
  [ -n "${BACKUP_S3_ACCESS_KEY:-}" ] && [ -n "${BACKUP_S3_SECRET_KEY:-}" ] \
    || die "BACKUP_S3_ACCESS_KEY and BACKUP_S3_SECRET_KEY must be set to upload or download backups"
  if [ -z "${BACKUP_S3_ENDPOINT:-}" ] && [ "${BACKUP_S3_REGION:-auto}" = auto ]; then
    die "BACKUP_S3_REGION: on AWS S3 (no BACKUP_S3_ENDPOINT), set it to the bucket's region, e.g. ap-southeast-1"
  fi
}

# s3 put <file> <key> | get <key> <file> | list <prefix> | exists <prefix>, with the BACKUP_S3_* settings.
s3() {
  : "${BACKUP_S3_BUCKET:?}"
  s3_check
  "$(backup_python)" - "$@" <<'PY'
import os, sys
import boto3
from botocore.config import Config
try:   # boto3 1.36+ sends checksums by default; some S3-compatible stores reject them
    config = Config(request_checksum_calculation="when_required", response_checksum_validation="when_required")
except TypeError:
    config = Config()
client = boto3.client(
    "s3",
    endpoint_url=os.environ.get("BACKUP_S3_ENDPOINT") or None,
    aws_access_key_id=os.environ["BACKUP_S3_ACCESS_KEY"],
    aws_secret_access_key=os.environ["BACKUP_S3_SECRET_KEY"],
    region_name=os.environ.get("BACKUP_S3_REGION") or "auto",
    config=config,
)
bucket = os.environ["BACKUP_S3_BUCKET"]
op, args = sys.argv[1], sys.argv[2:]
if op == "put":
    client.upload_file(args[0], bucket, args[1])
elif op == "get":
    client.download_file(bucket, args[0], args[1])
elif op == "exists":
    sys.exit(0 if client.list_objects_v2(Bucket=bucket, Prefix=args[0], MaxKeys=1).get("KeyCount") else 1)
elif op == "list":
    for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=args[0]):
        for obj in page.get("Contents", []):
            print(obj["LastModified"].strftime("%Y-%m-%d %H:%M"), f'{obj["Size"]:>12}', f's3://{bucket}/{obj["Key"]}')
PY
}

# s3_prefix: BACKUP_S3_PREFIX with a trailing slash (default backoffice/).
s3_prefix() {
  local p=${BACKUP_S3_PREFIX-backoffice/}
  [ -z "$p" ] || [ "${p%/}" != "$p" ] || p=$p/
  printf '%s\n' "$p"
}
