"""acct version / acct update, and the warning when the CLI and the server are different releases."""
import json
from unittest.mock import patch

import httpx
import pytest

from acct import __version__
from acct import version as v
from acct.main import app

MINOR = ".".join(__version__.split(".")[:2])
MAJOR, MINOR_N, _ = (int(x) for x in __version__.split("."))
NEWER = f"{MAJOR}.{MINOR_N + 1}.0"
OLDER = f"{MAJOR}.{MINOR_N - 1}.0" if MINOR_N else None


def test_same_minor_is_compatible():
    assert v.compare(f"{MINOR}.99") is None
    assert v.compare(None) is None
    assert v.compare("main") is None


def test_newer_server_says_update_the_cli():
    assert "acct update" in v.compare(NEWER)


@pytest.mark.skipif(OLDER is None, reason="no older minor in this major")
def test_older_server_says_the_operator_updates_it():
    message = v.compare(OLDER)
    assert "scripts/update.sh" in message and f"acct update --to v{OLDER}" in message


def test_header_warning_once(capsys, monkeypatch):
    monkeypatch.setattr(v, "_checked", False)
    response = httpx.Response(200, headers={"X-Backoffice-Version": NEWER})
    v.check_server_header(response)
    v.check_server_header(response)
    assert capsys.readouterr().err.count("warning:") == 1


def test_no_header_no_warning(capsys, monkeypatch):
    monkeypatch.setattr(v, "_checked", False)
    v.check_server_header(httpx.Response(200))
    assert capsys.readouterr().err == ""
    assert v._checked is False  # an older server: look again on the next response


def test_install_commands(monkeypatch):
    spec = f"git+https://github.com/{v.REPO}.git@v9.9.9#subdirectory=cli"
    monkeypatch.setattr(v.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(v, "install_kind", lambda: "pipx")
    assert v.install_command("v9.9.9") == ["pipx", "install", "--force", spec]
    monkeypatch.setattr(v, "install_kind", lambda: "uv")
    assert v.install_command("v9.9.9") == ["uv", "tool", "install", "--force", spec]
    monkeypatch.setattr(v, "install_kind", lambda: "pip")
    assert v.install_command("v9.9.9")[1:] == ["-m", "pip", "install", "--upgrade", spec]
    monkeypatch.setattr(v, "install_kind", lambda: "editable")
    assert v.install_command("v9.9.9") is None


def test_version_command(runner):
    server = {"version": NEWER, "commit": "abc", "schema": {"database": "a", "code": "b", "pending": True}}
    with patch.object(v, "server_version", return_value=server):
        result = runner.invoke(app, ["version"])
    assert result.exit_code == 0, result.output
    out = result.stdout
    body = json.loads(out[out.index("{"):out.rindex("}") + 1])
    assert body["cli"]["version"] == __version__
    assert body["server"]["version"] == NEWER
    assert "acct update" in result.stderr and "migrations" in result.stderr


def test_version_command_without_a_server(runner):
    with patch.object(v, "server_version", side_effect=httpx.ConnectError("refused")):
        result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert "refused" in result.stdout


def _release(tag):
    return {"tag": tag, "url": f"https://example.test/{tag}", "published": "", "notes": "## Features\n- a thing"}


def test_update_check_installs_nothing(runner):
    with patch.object(v, "latest_release", return_value=_release(f"v{NEWER}")), \
         patch.object(v, "server_version", side_effect=httpx.ConnectError("x")), \
         patch("subprocess.call") as call:
        result = runner.invoke(app, ["update", "--check"])
    assert result.exit_code == 0, result.output
    assert "a thing" in result.stdout
    call.assert_not_called()


def test_update_up_to_date(runner):
    with patch.object(v, "latest_release", return_value=_release(f"v{__version__}")), \
         patch.object(v, "server_version", side_effect=httpx.ConnectError("x")), \
         patch("subprocess.call") as call:
        result = runner.invoke(app, ["update", "--yes"])
    assert result.exit_code == 0
    assert "up to date" in result.stdout
    call.assert_not_called()


def test_update_installs_and_points_at_the_server_update(runner):
    with patch.object(v, "latest_release", return_value=_release(f"v{NEWER}")), \
         patch.object(v, "install_command", return_value=["pipx", "install", "--force", "spec"]), \
         patch.object(v, "server_version", return_value={"version": __version__}), \
         patch("subprocess.call", return_value=0) as call:
        result = runner.invoke(app, ["update", "--yes"])
    assert result.exit_code == 0, result.output
    call.assert_called_once_with(["pipx", "install", "--force", "spec"])
    assert f"scripts/update.sh --to v{NEWER}" in result.stdout


def test_update_from_a_checkout_refuses(runner):
    with patch.object(v, "latest_release", return_value=_release(f"v{NEWER}")), \
         patch.object(v, "install_command", return_value=None), \
         patch("subprocess.call") as call:
        result = runner.invoke(app, ["update", "--yes"])
    assert result.exit_code == 1
    assert "checkout" in result.output
    call.assert_not_called()


def test_update_without_releases(runner):
    with patch.object(v, "latest_release", return_value=None):
        result = runner.invoke(app, ["update", "--check"])
    assert result.exit_code == 1
    assert "no releases" in result.output


def test_update_strips_control_characters_from_notes(runner):
    rel = _release(f"v{NEWER}")
    rel["notes"] = "## Fixes\n- fix: \x1b]0;owned\x07title ‮evil"
    with patch.object(v, "latest_release", return_value=rel), \
         patch.object(v, "server_version", side_effect=httpx.ConnectError("x")):
        result = runner.invoke(app, ["update", "--check"])
    assert result.exit_code == 0
    assert "\x1b" not in result.stdout and "\x07" not in result.stdout and "‮" not in result.stdout
    assert "title" in result.stdout


@pytest.mark.parametrize("marker,kind", [("pipx_metadata.json", "pipx"), ("uv-receipt.toml", "uv"), (None, "pip")])
def test_install_kind_from_marker_files(tmp_path, monkeypatch, marker, kind):
    env = tmp_path / "somewhere" / "acct"
    env.mkdir(parents=True)
    if marker:
        (env / marker).write_text("")
    monkeypatch.setattr(v, "_checkout", lambda: None)
    monkeypatch.setattr(v.sys, "prefix", str(env))
    assert v.install_kind() == kind


def test_server_version_refreshes_an_expired_token(monkeypatch):
    tokens = iter(["expired", "fresh", "fresh"])
    current = {"token": next(tokens)}
    monkeypatch.setattr("acct.config.get_token", lambda: current["token"])

    def refresh():
        current["token"] = "fresh"
        return True

    monkeypatch.setattr("acct.api_client._try_refresh", refresh)

    def fake_get(url, headers, timeout):
        request = httpx.Request("GET", url)
        if headers.get("Authorization") == "Bearer fresh":
            return httpx.Response(200, json={"version": "0.2.0", "commit": "abc", "schema": {}}, request=request)
        return httpx.Response(200, json={"version": "0.2.0"}, request=request)

    monkeypatch.setattr(v.httpx, "get", fake_get)
    assert v.server_version("https://example.test")["commit"] == "abc"


def test_server_version_anonymous_needs_no_refresh(monkeypatch):
    monkeypatch.setattr("acct.config.get_token", lambda: None)
    monkeypatch.setattr("acct.api_client._try_refresh", lambda: pytest.fail("refreshed without a token"))
    monkeypatch.setattr(v.httpx, "get", lambda url, headers, timeout: httpx.Response(
        200, json={"version": "0.2.0"}, request=httpx.Request("GET", url)))
    assert v.server_version("https://example.test") == {"version": "0.2.0"}
