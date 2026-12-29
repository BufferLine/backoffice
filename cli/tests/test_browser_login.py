"""acct login in the browser: print a link and a code, poll until approved (like gh auth login)."""
from unittest.mock import patch

import httpx
import pytest

from acct.commands import auth
from acct.main import app

STARTED = {
    "device_code": "secret-device-code",
    "user_code": "BCDF-GHJK",
    "verification_uri": "https://bo.example.test/device",
    "verification_uri_complete": "https://bo.example.test/device?code=BCDF-GHJK",
    "expires_in": 600,
    "interval": 5,
}


def _resp(status, body):
    return httpx.Response(status, json=body, request=httpx.Request("POST", "https://bo.example.test"))


class FakeServer:
    def __init__(self, polls):
        self.polls = list(polls)
        self.calls = []

    def post(self, url, json, timeout):
        self.calls.append((url, json))
        if url.endswith("/api/auth/device"):
            return _resp(200, STARTED)
        status, body = self.polls.pop(0)
        return _resp(status, body)


@pytest.fixture(autouse=True)
def _isolated(mock_credentials, monkeypatch):
    """Never read or write the real ~/.acct."""
    from acct import config

    monkeypatch.delenv("ACCT_PROFILE", raising=False)
    monkeypatch.setattr(config, "_active_profile", None)
    yield


@pytest.fixture
def no_wait():
    with patch.object(auth.time, "sleep"), patch.object(auth.webbrowser, "open") as opened:
        yield opened


def test_browser_login_prints_link_and_code_then_saves_tokens(runner, no_wait):
    server = FakeServer([(202, {"status": "pending"}), (429, {"detail": "slow"}),
                         (200, {"access_token": "acc", "refresh_token": "ref"})])
    with patch.object(auth.httpx, "post", server.post), \
         patch.object(auth, "save_credentials") as save, \
         patch.object(auth, "api_get", return_value={"email": "me@example.test", "companies": []}):
        result = runner.invoke(app, ["login", "--api-url", "https://bo.example.test"])
    assert result.exit_code == 0, result.output
    assert STARTED["verification_uri_complete"] in result.stdout
    assert "BCDF-GHJK" in result.stdout
    assert "Logged in as me@example.test (in the browser)" in result.stdout
    save.assert_called_once_with("acc", "https://bo.example.test", refresh_token="ref")
    no_wait.assert_called_once_with(STARTED["verification_uri_complete"])
    assert server.calls[0][1]["client_name"].startswith("acct on ")
    assert all(json == {"device_code": "secret-device-code"} for _, json in server.calls[1:])
    assert "secret-device-code" not in result.output


def test_no_browser_still_prints_the_link(runner, no_wait):
    server = FakeServer([(200, {"access_token": "acc", "refresh_token": "ref"})])
    with patch.object(auth.httpx, "post", server.post), patch.object(auth, "save_credentials"), \
         patch.object(auth, "api_get", return_value={"email": "me@example.test", "companies": []}):
        result = runner.invoke(app, ["login", "--api-url", "https://bo.example.test", "--no-browser"])
    assert result.exit_code == 0, result.output
    assert STARTED["verification_uri_complete"] in result.stdout
    no_wait.assert_not_called()


def test_denied(runner, no_wait):
    server = FakeServer([(403, {"detail": "The login was denied in the browser"})])
    with patch.object(auth.httpx, "post", server.post), patch.object(auth, "save_credentials") as save:
        result = runner.invoke(app, ["login", "--api-url", "https://bo.example.test"])
    assert result.exit_code == 1
    assert "denied" in result.output
    save.assert_not_called()


def test_older_server_says_use_the_password(runner, no_wait):
    def post(url, json, timeout):
        return _resp(404, {"detail": "Not Found"})
    with patch.object(auth.httpx, "post", post):
        result = runner.invoke(app, ["login", "--api-url", "https://bo.example.test"])
    assert result.exit_code == 1
    assert "acct login --email" in result.output


def test_email_still_asks_for_the_password(runner):
    with patch.object(auth, "browser_login") as browser, patch.object(auth, "save_credentials"), \
         patch.object(auth, "password_login", return_value={"access_token": "a", "refresh_token": "r"}), \
         patch.object(auth, "_company_hint"):
        result = runner.invoke(app, ["login", "--api-url", "https://bo.example.test", "--email", "me@example.test"],
                               input="hunter22\n")
    assert result.exit_code == 0, result.output
    browser.assert_not_called()


def test_password_without_email_fails_fast(runner):
    with patch.object(auth, "browser_login") as browser:
        result = runner.invoke(app, ["login", "--api-url", "https://bo.example.test", "--password", "x"])
    assert result.exit_code == 2
    assert "--password needs --email" in result.output
    browser.assert_not_called()


def test_a_link_to_another_host_is_shown_but_not_opened(runner, no_wait):
    started = dict(STARTED, verification_uri_complete="file:///etc/passwd\x1b[2J",
                   user_code="BCDF-GHJK\x1b]0;x\x07")

    class Server(FakeServer):
        def post(self, url, json, timeout):
            if url.endswith("/api/auth/device"):
                return _resp(200, started)
            return super().post(url, json, timeout)

    server = Server([(403, {"detail": "denied"})])
    with patch.object(auth.httpx, "post", server.post):
        result = runner.invoke(app, ["login", "--api-url", "https://bo.example.test"])
    no_wait.assert_not_called()
    assert "\x1b" not in result.output and "\x07" not in result.output


def _login(runner, *args):
    """Run acct login against a server that approves at once; returns the result and the URLs called."""
    server = FakeServer([(200, {"access_token": "new", "refresh_token": "ref"})])
    with patch.object(auth.httpx, "post", server.post), \
         patch.object(auth, "api_get", return_value={"email": "me@example.test", "companies": []}):
        result = runner.invoke(app, ["login", *args])
    return result, [url for url, _ in server.calls]


def test_login_again_goes_to_the_saved_server(runner, no_wait):
    from acct import config

    config.save_credentials("expired", "https://bo.example.test")
    result, urls = _login(runner)
    assert result.exit_code == 0, result.output
    assert urls and all(u.startswith("https://bo.example.test/") for u in urls)
    assert config.get_api_url() == "https://bo.example.test" and config.get_token() == "new"


def test_first_login_defaults_to_localhost(runner, no_wait):
    result, urls = _login(runner)
    assert result.exit_code == 0, result.output
    assert urls and all(u.startswith("http://localhost:8000/") for u in urls)


def test_each_profile_uses_its_own_saved_server(runner, no_wait, monkeypatch):
    from acct import config

    config.save_credentials("prod", "https://bo.example.test")
    monkeypatch.setenv("ACCT_PROFILE", "local")
    result, urls = _login(runner)
    assert result.exit_code == 0, result.output
    assert urls and all(u.startswith("http://localhost:8000/") for u in urls)


def test_another_server_is_still_refused_when_named(runner, no_wait):
    from acct import config

    config.save_credentials("prod", "https://bo.example.test")
    result, urls = _login(runner, "--api-url", "http://localhost:8000")
    assert result.exit_code == 1 and not urls
    assert config.get_token() == "prod"
