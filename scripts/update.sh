#!/usr/bin/env bash
# Updates a self-hosted backoffice (the native install: scripts/setup-production.sh) to a release.
#
#   scripts/update.sh                  the latest release (the newest vX.Y.Z tag)
#   scripts/update.sh --to v0.3.0      that release
#   scripts/update.sh --to main        the newest commit on main (unreleased; at your own risk)
#   scripts/update.sh --check          only say what runs now and what would be installed
#
# Steps: stop the service, back up the database (scripts/backup.sh), check out the release,
# install, migrate, start, and check /health. If installing or migrating fails, the code goes back
# to what ran before and the service starts again (a failed migration changes nothing: all of an
# update's migrations run in one transaction). If the new release doesn't come up healthy after
# migrating, it stops and says how to restore the backup. Read the release notes and
# docs/upgrading.md first.
#
# Settings: HEALTH_URL (default http://127.0.0.1:8000/health), SKIP_BACKUP=1 (not recommended).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
cd "$PROJECT_DIR"

PLIST_PATH="$HOME/Library/LaunchAgents/com.backoffice.server.plist"
HEALTH_URL=${HEALTH_URL:-http://127.0.0.1:8000/health}
target=latest check=0
while [ $# -gt 0 ]; do
  case $1 in
    --to) target=${2:?--to needs a release (vX.Y.Z), latest or main}; shift 2 ;;
    --check) check=1; shift ;;
    -h | --help) sed -n '2,16p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1 (see --help)" >&2; exit 2 ;;
  esac
done

version_of() {  # the release number in backend/app/version.py at a commit (empty before 0.2.0)
  { git show "$1:backend/app/version.py" 2>/dev/null || true; } | sed -n 's/^__version__ = "\(.*\)"$/\1/p'
}
latest_release() {  # the newest vX.Y.Z tag; pre-releases (v1.0.0-rc1) and other tags don't count
  { git tag --list 'v*' | grep -E '^v[0-9]+\.[0-9]+\.[0-9]+$' || true; } | sort -V | tail -n 1
}
stop_service() {
  if [ -f "$PLIST_PATH" ]; then launchctl unload "$PLIST_PATH" 2>/dev/null || true
  else echo "No launchd service found. Stop the server yourself before going on."; fi
}
start_service() {
  if [ -f "$PLIST_PATH" ]; then launchctl load "$PLIST_PATH"
  else echo "No launchd service found. Start it yourself."; fi
}
# Each step checked on its own: `set -e` doesn't apply inside a function called from `if !`.
install_and_migrate() {
  (
    cd backend || exit 1
    # shellcheck disable=SC1091
    source .venv/bin/activate || exit 1
    pip install -e "." -q || exit 1
    if [ -f "$PROJECT_DIR/.env.production" ]; then
      set -a
      # shellcheck disable=SC1091
      source "$PROJECT_DIR/.env.production" || exit 1
      set +a
    fi
    alembic upgrade head || exit 1
  )
}
healthy() {
  [ -f "$PLIST_PATH" ] || return 0  # we didn't start it; the operator checks it
  for _ in $(seq 1 30); do
    curl -fsS -m 3 "$HEALTH_URL" >/dev/null 2>&1 && return 0
    sleep 2
  done
  return 1
}

service_loaded() { launchctl list com.backoffice.server >/dev/null 2>&1; }


echo "=== Updating Backoffice ==="
git fetch --quiet --tags origin
case $target in
  latest)
    ref=$(latest_release)
    [ -n "$ref" ] || { echo "No releases (vX.Y.Z tags) yet. Use --to main for the newest commit." >&2; exit 1; }
    ;;
  main) ref=origin/main ;;
  v[0-9]*) ref=$target ;;
  [0-9]*) ref=v$target ;;
  *) echo "--to takes a release (vX.Y.Z), latest or main, not $target" >&2; exit 2 ;;
esac
new=$(git rev-parse --verify --quiet "$ref^{commit}") || { echo "No release $ref (see git tag --list 'v*')" >&2; exit 1; }
old=$(git rev-parse HEAD)
old_name=$(git describe --tags --always "$old")
old_version=$(version_of "$old")
new_version=$(version_of "$new")
echo "Running:  ${old_version:-before 0.2.0} ($old_name)"
echo "Target:   ${new_version:-?} ($ref, $(git rev-parse --short "$new"))"

if [ "$new" = "$old" ]; then
  echo "Already up to date."
  # A previous run may have stopped it.
  if [ "$check" = 0 ] && [ -f "$PLIST_PATH" ] && ! service_loaded; then echo "Starting the service..."; start_service; fi
  exit 0
fi
if [ -n "$old_version" ] && [ -n "$new_version" ] && [ "$old_version" != "$new_version" ] &&
   [ "$(printf '%s\n%s\n' "$old_version" "$new_version" | sort -V | head -n 1)" = "$new_version" ]; then
  echo "!!! $new_version is older than the running $old_version. Going back means restoring the backup taken" >&2
  echo "!!! before the update (scripts/restore.sh), then checking out the old release: docs/backup.md." >&2
  exit 1
fi
if [ "$ref" != origin/main ] && git merge-base --is-ancestor "$new" "$old"; then
  echo "!!! This checkout ($old_name) already has everything in $ref, and newer commits from main." >&2
  echo "!!! Wait for the next release, or follow main: scripts/update.sh --to main." >&2
  [ "$check" = 1 ] && exit 0
  exit 1
fi
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "!!! This checkout has local changes (git status) that the update would overwrite. Commit or" >&2
  echo "!!! stash them first." >&2
  exit 1
fi
migrations=$(git diff --name-only --diff-filter=A "$old" "$new" -- backend/alembic/versions | grep -c '\.py$' || true)
echo "New database migrations: $migrations"
case $ref in v*) echo "Release notes: https://github.com/BufferLine/backoffice/releases/tag/$ref" ;; esac
echo "Upgrade steps for some releases: docs/upgrading.md"
[ "$check" = 1 ] && exit 0

# Stop the server first: so the backup holds every last write, a running server holds locks the
# migration needs, and old code cannot write to the migrated schema.
# If anything below fails unexpectedly or the update is interrupted (Ctrl-C), say where it stopped.
stage=stop
on_abort() {
  trap - ERR INT TERM
  echo ""
  echo "!!! The update stopped during: $stage. The service is STOPPED."
  if [ "$stage" = checkout ] || [ "$stage" = install ]; then
    git checkout --quiet --detach "$old" 2>/dev/null && echo "!!! The code is back on $old_name; the database is unchanged."
    echo "!!! Rerun scripts/update.sh (it reinstalls and starts the service), or start it: launchctl load $PLIST_PATH"
  else
    echo "!!! Checked out: $(git describe --tags --always HEAD). Rerun scripts/update.sh, or start the service:"
    echo "!!! launchctl load $PLIST_PATH. The backup from step 2 restores with scripts/restore.sh (docs/backup.md)."
  fi
  exit 1
}
trap on_abort ERR INT TERM

echo "[1/5] Stopping the service..."
stop_service
stage=backup

# A copy of the database from just before the migration (docs/backup.md), taken with the code
# that is running now, before anything changes.
echo "[2/5] Backing up the database..."
if [ "${SKIP_BACKUP:-}" = 1 ]; then
  echo "SKIP_BACKUP=1: no backup taken."
elif ! scripts/backup.sh; then
  start_service
  echo "!!! The backup failed, so nothing was updated: the code and the database are unchanged and the"
  echo "!!! service is running again. Fix the error above and rerun (or, at your own risk, SKIP_BACKUP=1)."
  exit 1
fi

echo "[3/5] Checking out $ref..."
stage=checkout
if ! git checkout --quiet --detach "$new"; then
  trap - ERR INT TERM
  start_service
  echo "!!! Could not check out $ref (see above; e.g. an untracked file in the way). Nothing changed and the"
  echo "!!! service is running again."
  exit 1
fi
stage=install

echo "[4/5] Installing backend dependencies and running migrations..."
if ! install_and_migrate; then
  echo "!!! Installing or migrating $ref failed (a failed migration changes nothing). Going back to $old_name..."
  git checkout --quiet --detach "$old"
  if install_and_migrate; then
    start_service
    echo "!!! Back on $old_name, and the service is running again. Fix the error above and rerun."
  else
    echo "!!! Could not reinstall $old_name either: the service is STOPPED. Fix the error above, or restore"
    echo "!!! the backup from step 2 (scripts/restore.sh, docs/backup.md)."
  fi
  exit 1
fi

echo "[5/5] Starting the service..."
stage="start (the database is migrated to $ref)"
start_service
if ! healthy; then
  echo "!!! $ref is migrated but $HEALTH_URL doesn't answer (see the server log). The old code may not"
  echo "!!! work with the migrated database, so nothing was rolled back. To go back: stop the service,"
  echo "!!! restore the backup from step 2 (scripts/restore.sh, docs/backup.md), then git checkout $old_name."
  exit 1
fi

trap - ERR INT TERM
echo ""
echo "=== Updated to ${new_version:-$ref} ==="
