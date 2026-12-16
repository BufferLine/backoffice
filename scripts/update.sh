#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
cd "$PROJECT_DIR"

echo "=== Updating Backoffice ==="

# Stop the server first: so the backup holds every last write, a running server holds locks the
# migration needs, and old code cannot write to the migrated schema.
PLIST_PATH="$HOME/Library/LaunchAgents/com.backoffice.server.plist"
echo "[1/5] Stopping the service..."
if [ -f "$PLIST_PATH" ]; then
    launchctl unload "$PLIST_PATH" 2>/dev/null || true
else
    echo "No launchd service found. Stop the server yourself before going on."
fi

# A copy of the database from just before the migration (docs/backup.md), taken with the code
# that is running now, before anything changes. With .env.backup it is encrypted and uploaded
# like the daily backups; without it, a plain dump goes to backups/.
echo "[2/5] Backing up the database..."
if [ "${SKIP_BACKUP:-}" = 1 ]; then
    echo "SKIP_BACKUP=1: no backup taken."
elif ! scripts/backup.sh; then
    [ -f "$PLIST_PATH" ] && launchctl load "$PLIST_PATH"
    echo "!!! The backup failed, so nothing was updated: the code and the database are unchanged and the"
    echo "!!! service is running again. Fix the error above and rerun (or, at your own risk, SKIP_BACKUP=1)."
    exit 1
fi

trap 'echo ""; echo "!!! Update failed: the service is STOPPED. A failed migration is rolled back (the database is unchanged)."; echo "!!! Fix the error above, then rerun scripts/update.sh, or restore the backup from step 2 (docs/backup.md)."' ERR

echo "[3/5] Pulling latest code..."
git pull origin main

echo "[4/5] Installing backend dependencies and running migrations..."
cd backend
source .venv/bin/activate
pip install -e "." -q
# Load production env if exists
if [ -f "$PROJECT_DIR/.env.production" ]; then
    set -a; source "$PROJECT_DIR/.env.production"; set +a
fi
alembic upgrade head
cd ..

echo "[5/5] Starting the service..."
if [ -f "$PLIST_PATH" ]; then
    launchctl load "$PLIST_PATH"
    echo "Service started."
else
    echo "No launchd service found. Start manually."
fi

echo ""
echo "=== Update Complete ==="
