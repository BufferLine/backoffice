"""Which release this CLI is, how it was installed, and the releases published on GitHub.

Releases are git tags v<major>.<minor>.<patch> with a GitHub Release (scripts/release.sh). The CLI
and the server work together within one major.minor; a different one gets a warning.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from importlib import metadata
from pathlib import Path
from typing import Optional
from urllib.parse import unquote, urlparse

import httpx
import typer

from acct import __version__

# Forks publish their own releases: ACCT_RELEASE_REPO=owner/name.
REPO = os.environ.get("ACCT_RELEASE_REPO", "BufferLine/backoffice")
GITHUB_API = "https://api.github.com"


class ReleaseError(Exception):
    pass


def parse(version: Optional[str]) -> Optional[tuple[int, int, int]]:
    """'0.2.0' or 'v0.2.0' -> (0, 2, 0); None if it isn't a plain release version."""
    if not version:
        return None
    parts = version.strip().removeprefix("v").split(".")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        return None
    return int(parts[0]), int(parts[1]), int(parts[2])


def _direct_url() -> dict:
    """pip's record of where this CLI was installed from (PEP 610), if any."""
    try:
        text = metadata.distribution("backoffice-cli").read_text("direct_url.json")
    except metadata.PackageNotFoundError:
        return {}
    try:
        return json.loads(text) if text else {}
    except ValueError:
        return {}


def _checkout() -> Optional[Path]:
    """The source folder of an editable install (pip install -e cli)."""
    info = _direct_url()
    if not (info.get("dir_info") or {}).get("editable"):
        return None
    url = urlparse(info.get("url", ""))
    return Path(unquote(url.path)) if url.scheme == "file" else None


def cli_commit() -> Optional[str]:
    """The commit this CLI was installed from: pip records it for git+https installs."""
    commit = (_direct_url().get("vcs_info") or {}).get("commit_id")
    if commit:
        return commit
    checkout = _checkout()
    if checkout is not None:
        try:
            out = subprocess.run(["git", "-C", str(checkout), "rev-parse", "HEAD"],
                                 capture_output=True, text=True, timeout=5, check=True)
            return out.stdout.strip() or None
        except (OSError, subprocess.SubprocessError):
            return None
    return None


def install_kind() -> str:
    """editable (a checkout), pipx, uv (uv tool) or pip."""
    if _checkout() is not None:
        return "editable"
    prefix = Path(sys.prefix)
    # The files pipx and uv write into the environments they make; else guess from the path.
    if (prefix / "pipx_metadata.json").is_file():
        return "pipx"
    if (prefix / "uv-receipt.toml").is_file():
        return "uv"
    if prefix.parent.name == "venvs" and len(prefix.parts) >= 3 and "pipx" in prefix.parts[-3]:
        return "pipx"
    if prefix.parent.name == "tools" and prefix.parent.parent.name == "uv":
        return "uv"
    return "pip"


def install_command(tag: str) -> Optional[list[str]]:
    """The command that installs release `tag` the way this CLI was installed; None for a checkout."""
    spec = f"git+https://github.com/{REPO}.git@{tag}#subdirectory=cli"
    kind = install_kind()
    if kind == "editable":
        return None
    if kind == "pipx" and shutil.which("pipx"):
        return ["pipx", "install", "--force", spec]
    if kind == "uv" and shutil.which("uv"):
        return ["uv", "tool", "install", "--force", spec]
    return [sys.executable, "-m", "pip", "install", "--upgrade", spec]


def compare(server_version: Optional[str]) -> Optional[str]:
    """A warning when the CLI and the server are different major.minor releases, else None."""
    server, cli = parse(server_version), parse(__version__)
    if server is None or cli is None or server[:2] == cli[:2]:
        return None
    if server > cli:
        return (f"acct {__version__} is older than the server ({server_version}); "
                f"some commands may fail. Update it: acct update")
    return (f"the server runs {server_version}, older than acct {__version__}; some commands may fail. "
            f"Its operator updates it on the server (scripts/update.sh --to v{__version__}), "
            f"or install the matching CLI: acct update --to v{server_version.removeprefix('v')}")


_checked = False


def check_server_header(response: httpx.Response) -> None:
    """Warn once per run when the server's X-Backoffice-Version differs from this CLI's."""
    global _checked
    if _checked:
        return
    server = response.headers.get("x-backoffice-version")
    if not server:
        return
    _checked = True
    message = compare(server)
    if message:
        typer.echo(f"warning: {message}", err=True)


def _github(path: str) -> Optional[dict]:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": f"backoffice-cli/{__version__}"}
    try:
        resp = httpx.get(f"{GITHUB_API}/repos/{REPO}{path}", headers=headers, timeout=15)
    except httpx.HTTPError as e:
        raise ReleaseError(f"could not reach GitHub to look for releases: {e}") from e
    if resp.status_code == 404:
        return None
    if resp.status_code != 200:
        raise ReleaseError(f"GitHub answered {resp.status_code} for {REPO}{path}")
    return resp.json()


def _release(data: dict) -> dict:
    return {
        "tag": data.get("tag_name", ""),
        "url": data.get("html_url", ""),
        "published": data.get("published_at", ""),
        "notes": data.get("body") or "",
    }


def latest_release() -> Optional[dict]:
    data = _github("/releases/latest")
    return _release(data) if data else None


def release(tag: str) -> Optional[dict]:
    tag = tag if tag.startswith("v") else f"v{tag}"
    data = _github(f"/releases/tags/{tag}")
    return _release(data) if data else None


def server_version(api_url: str) -> dict:
    """GET /api/version on the server; raises httpx.HTTPError.

    Anyone gets the release number; signed in (this profile's token, if any), also the commit and
    whether the database has migrations that haven't run.
    """
    from acct.config import get_token

    def get() -> httpx.Response:
        token = get_token()
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return httpx.get(f"{api_url.rstrip('/')}/api/version", headers=headers, timeout=10)

    resp = get()
    if resp.status_code == 404:
        raise httpx.HTTPError("the server has no /api/version: it runs a release older than 0.2.0")
    resp.raise_for_status()
    body = resp.json()
    # An expired access token gets the anonymous answer (no 401): refresh it once and ask again.
    if "commit" not in body and get_token():
        from acct.api_client import _try_refresh

        if _try_refresh():
            retry = get()
            if retry.is_success:
                body = retry.json()
    return body
