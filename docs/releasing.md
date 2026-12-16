# Releasing (maintainers)

A release is a git tag `vX.Y.Z` with a GitHub Release. `acct update` installs the CLI from it, and
`scripts/update.sh` updates a server to it ([Upgrading](upgrading.md)). The backend, the CLI and the
frontend carry the same version: `backend/app/version.py`, `cli/acct/__init__.py`,
`frontend/package.json` (a unit test checks they agree).

## Version numbers

`MAJOR.MINOR.PATCH`, with these meanings for the people who run their own server:

- **PATCH**: fixes only. No migrations that change data, no API changes.
- **MINOR**: new features, migrations, and changes a CLI of the same minor understands. A CLI and a
  server of different minors work together where they can, and the CLI warns about the difference.
- **MAJOR** (from 1.0): breaking changes to the API, the CLI or the upgrade path. While the major is
  0, a breaking change raises the minor and is listed in the release notes and in
  [Upgrading](upgrading.md).

## Making a release

```bash
git switch main && git pull
scripts/release.sh 0.3.0
```

It checks that `main` is clean and current, sets the version in all three places on a new branch
`release/v0.3.0`, commits `chore: release v0.3.0`, prints the release notes and opens a pull request
with them. Before merging:

- If the release needs steps beyond `scripts/update.sh` (a new setting, a manual data change, a
  breaking API change), add a section for it to [Upgrading](upgrading.md) in the same PR.
- CI must pass.

Merging the PR publishes the release: `.github/workflows/release.yml` sees the new version on
`main`, tags the merge commit `v0.3.0` and creates the GitHub Release with the notes from
`scripts/release-notes.sh`. Re-running it for a version that is already tagged does nothing.

It also moves the `stable` branch to the new release (fast-forward only; not for a patch to an
older line). The install instructions say `@stable` ([CLI guide](cli-guide.md#installation),
[AI agents](agents.md)), so they never need editing for a release. Don't commit to `stable`.

## Release notes

`scripts/release-notes.sh [FROM] [TO]` builds them from the
[conventional commit](https://www.conventionalcommits.org) subjects since the previous tag:

- **Before you update**: new database migrations, and breaking changes (`feat!:` / `fix(api)!:`
  subjects, or a `BREAKING CHANGE:` footer). Mark breaking changes this way in the squash commit
  message, or they will be listed as ordinary changes.
- Features (`feat`), Fixes (`fix`), Documentation (`docs`), Other.
- How to update the server and the CLI.

## BufferLine's own server

BufferLine's production server deploys every push to `main` (it runs changes before they are
released) and is unaffected by tags. Outside servers update only to releases.

## Changing `scripts/update.sh`

An update to a release runs the script of the release the server is on, not the new one's:
bash keeps reading the file it started with. A change to the update steps (a new install step, a
frontend build) takes effect from the update after the release that brings it. If a release needs
a step the previous script doesn't do, say so under "Before you update" in its notes and in
[Upgrading](upgrading.md).

If installing or migrating fails, the script goes back to the previous release's code and
reinstalls it; packages the new release upgraded may stay at the newer versions if the old
release's version ranges allow them.
