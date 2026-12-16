#!/usr/bin/env bash
# Starts a release: sets the version everywhere and opens a pull request (maintainers).
#
#   scripts/release.sh 0.3.0
#
# On an up-to-date, clean main: makes branch release/v0.3.0 with the new version in
# backend/app/version.py, cli/acct/__init__.py and frontend/package.json (+ lock), commits
# "chore: release v0.3.0", pushes it and opens a PR whose body is the release notes.
# Merging that PR publishes the release: .github/workflows/release.yml tags v0.3.0 and creates
# the GitHub Release. Guide: docs/releasing.md
set -euo pipefail
cd "$(dirname "$0")/.."

new=${1:?usage: scripts/release.sh X.Y.Z}
new=${new#v}
[[ $new =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "not a version: $new (X.Y.Z)" >&2; exit 2; }
current=$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' backend/app/version.py)
if [ "$new" = "$current" ] || [ "$(printf '%s\n%s\n' "$current" "$new" | sort -V | tail -n 1)" != "$new" ]; then
  echo "$new is not newer than the current $current" >&2; exit 1
fi

git fetch --quiet --tags origin
[ "$(git rev-parse --abbrev-ref HEAD)" = main ] || { echo "switch to main first" >&2; exit 1; }
[ -z "$(git status --porcelain --untracked-files=no)" ] || { echo "main has local changes" >&2; exit 1; }
[ "$(git rev-parse HEAD)" = "$(git rev-parse origin/main)" ] || { echo "main isn't origin/main: git pull first" >&2; exit 1; }
! git rev-parse -q --verify "refs/tags/v$new" >/dev/null || { echo "v$new already exists" >&2; exit 1; }

branch=release/v$new
git switch --quiet -c "$branch"
python3 - "$new" <<'EOF'
import json, re, sys
new = sys.argv[1]
for path in ("backend/app/version.py", "cli/acct/__init__.py"):
    text = open(path).read()
    text, n = re.subn(r'^__version__ = "[^"]+"$', f'__version__ = "{new}"', text, flags=re.M)
    assert n == 1, path
    open(path, "w").write(text)
for path, keys in (("frontend/package.json", [()]), ("frontend/package-lock.json", [(), ("packages", "")])):
    data = json.load(open(path))
    for key in keys:
        node = data
        for k in key:
            node = node[k]
        node["version"] = new
    open(path, "w").write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
EOF
git add backend/app/version.py cli/acct/__init__.py frontend/package.json frontend/package-lock.json
git commit --quiet -m "chore: release v$new"

notes=$(scripts/release-notes.sh "" HEAD)
echo "$notes"
echo ""
git push --quiet -u origin "$branch"
if command -v gh >/dev/null; then
  gh pr create --base main --head "$branch" --title "chore: release v$new" --body "$notes

Merging publishes v$new (.github/workflows/release.yml)."
else
  echo "Pushed $branch. Open a pull request to main; merging it publishes v$new."
fi
