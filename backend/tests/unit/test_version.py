"""One release number across the backend, the CLI and the frontend, and how the commit is found."""
import json
import re
from pathlib import Path

import pytest

from app import version
from app.version import __version__, parse

REPO = Path(__file__).resolve().parents[3]


def test_backend_cli_and_frontend_share_the_version():
    # scripts/release.sh changes all of them; a release tag is v<this>.
    cli = re.search(r'^__version__ = "([^"]+)"', (REPO / "cli/acct/__init__.py").read_text(), re.M).group(1)
    package = json.loads((REPO / "frontend/package.json").read_text())["version"]
    lock = json.loads((REPO / "frontend/package-lock.json").read_text())
    assert parse(__version__) is not None
    assert cli == __version__
    assert package == __version__
    assert lock["version"] == __version__
    assert lock["packages"][""]["version"] == __version__


@pytest.mark.parametrize("text, expected", [
    ("0.2.0", (0, 2, 0)), ("v1.10.3", (1, 10, 3)), ("v0.0.1", (0, 0, 1)),
    ("0.2", None), ("0.2.0-rc1", None), ("main", None), ("", None),
])
def test_parse(text, expected):
    assert parse(text) == expected


def _commit(monkeypatch, tmp_path, env=None, revision=None, git=False):
    version.commit.cache_clear()
    monkeypatch.setattr(version, "_REPO", tmp_path)
    monkeypatch.delenv("BACKOFFICE_COMMIT", raising=False)
    if env is not None:
        monkeypatch.setenv("BACKOFFICE_COMMIT", env)
    if revision is not None:
        (tmp_path / "REVISION").write_text(revision)
    try:
        return version.commit()
    finally:
        version.commit.cache_clear()


def test_commit_prefers_the_environment(monkeypatch, tmp_path):
    assert _commit(monkeypatch, tmp_path, env="abc123", revision="def456\n") == "abc123"


def test_commit_from_a_revision_file(monkeypatch, tmp_path):
    # Deploy tools that copy the code without .git write REVISION.
    assert _commit(monkeypatch, tmp_path, revision="def456\n") == "def456"


def test_commit_unknown_without_git_or_revision(monkeypatch, tmp_path):
    assert _commit(monkeypatch, tmp_path) is None


def test_commit_from_git_in_this_checkout():
    version.commit.cache_clear()
    if not (REPO / ".git").exists():
        pytest.skip("not a git checkout")
    assert re.fullmatch(r"[0-9a-f]{40}", version.commit() or "")
