#!/usr/bin/env bash
# Release notes from the conventional commits between two refs (the release workflow uses it).
#
#   scripts/release-notes.sh                 from the previous vX.Y.Z tag to HEAD
#   scripts/release-notes.sh v0.2.0 v0.3.0   between two refs
#
# Upgrade notes come first: new database migrations and breaking changes (`type!:` or a
# "BREAKING CHANGE" footer), which an operator has to know about before updating.
set -euo pipefail
cd "$(dirname "$0")/.."

to=${2:-HEAD}
# The newest release (vX.Y.Z; not a pre-release like v1.0.0-rc1) before $to.
previous_release() {
  { git tag --list 'v*' --merged "$to^" 2>/dev/null | grep -E '^v[0-9]+\.[0-9]+\.[0-9]+$' || true; } | sort -V | tail -n 1
}
from=${1:-$(previous_release)}
version=$(git show "$to:backend/app/version.py" | sed -n 's/^__version__ = "\(.*\)"$/\1/p')
repo=${GITHUB_REPOSITORY:-BufferLine/backoffice}

how_to_update() {
  cat <<EOF

## How to update

- **Server** (native install): \`scripts/update.sh --to v$version\`. It backs up the database, migrates and
  rolls back the code if installing or migrating fails. Read [docs/upgrading.md](https://github.com/$repo/blob/v$version/docs/upgrading.md) first.
- **CLI**: \`acct update\` (or \`pipx install --force "git+https://github.com/$repo.git@v$version#subdirectory=cli"\`).
- Check both with \`acct version\`.
EOF
}

if [ -z "$from" ]; then
  echo "The first release with a version number. Installations that ran \`main\` before are on the same code;"
  echo "\`acct version\` and \`GET /api/version\` now say which release and commit run."
  how_to_update
  exit 0
fi

feat=() fix=() docs=() other=() breaking=()
while IFS=$'\x1f' read -r -d $'\x1e' subject body; do
  subject=${subject#$'\n'}
  [ -n "$subject" ] || continue
  type=${subject%%:*}
  case $subject in chore:\ release\ v*) continue ;; esac
  if [[ $type == *'!' ]] || [[ $body == *"BREAKING CHANGE"* ]]; then breaking+=("$subject"); fi
  case ${type%%(*} in
    feat | feat!) feat+=("$subject") ;;
    fix | fix!) fix+=("$subject") ;;
    docs) docs+=("$subject") ;;
    *) other+=("$subject") ;;
  esac
done < <(git log --reverse --format='%s%x1f%b%x1e' "$from..$to")

migrations=$(git diff --name-only --diff-filter=A "$from" "$to" -- backend/alembic/versions | grep -c '\.py$' || true)

section() {  # title, items...
  local title=$1; shift
  [ $# -gt 0 ] || return 0
  printf '\n## %s\n\n' "$title"
  printf -- '- %s\n' "$@"
}

echo "Changes since $from."
if [ "$migrations" -gt 0 ] || [ ${#breaking[@]} -gt 0 ]; then
  printf '\n## Before you update\n\n'
  [ "$migrations" -gt 0 ] && echo "- $migrations new database migration(s). \`scripts/update.sh\` backs up the database first; back up yourself if you update another way."
  [ ${#breaking[@]} -gt 0 ] && printf -- '- Breaking: %s\n' "${breaking[@]}"
  echo "- Steps for this release, if any: [docs/upgrading.md](https://github.com/$repo/blob/v$version/docs/upgrading.md)"
fi
section "Features" "${feat[@]+"${feat[@]}"}"
section "Fixes" "${fix[@]+"${fix[@]}"}"
section "Documentation" "${docs[@]+"${docs[@]}"}"
section "Other" "${other[@]+"${other[@]}"}"
how_to_update
