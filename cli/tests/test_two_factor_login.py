"""acct login --email on an account with two-factor authentication: asks for the code."""
from unittest.mock import patch

import httpx
import pytest

from acct.commands import auth
from acct.main import app

REQ = httpx.Request("POST", "https://bo.example.test/api/auth/login")
NEED = httpx.Response(401, json={"detail": "Two-factor code required"}, headers={"X-Two-Factor": "required"}, request=REQ)
WRONG = httpx.Response(401, json={"detail": "Wrong or already used two-factor code"},
                       headers={"X-Two-Factor": "required"}, request=REQ)
OK = httpx.Response(200, json={"access_token": "acc", "refresh_token": "ref"}, request=REQ)


@pytest.fixture(autouse=True)
def _isolated(mock_credentials, monkeypatch):
    """Never read or write the real ~/.acct."""
    from acct import config

    monkeypatch.delenv("ACCT_PROFILE", raising=False)
    monkeypatch.setattr(config, "_active_profile", None)
    yield


def _login(runner, responses, args=(), stdin=""):
    sent = []

    def fake_request(method, path, **kwargs):
        sent.append(dict(kwargs["json"]))
        return responses.pop(0)

    with patch.object(auth, "_request", fake_request), patch.object(auth, "save_credentials") as save:
        result = runner.invoke(app, ["login", "--api-url", "https://bo.example.test", "--email", "me@example.test",
                                     "--password", "pw", *args], input=stdin)
    return result, sent, save


def test_asks_for_the_code(runner):
    result, sent, save = _login(runner, [NEED, WRONG, OK], stdin="000000\n123456\n")
    assert result.exit_code == 0, result.output
    assert [b.get("otp") for b in sent] == [None, "000000", "123456"]
    assert "Wrong or already used" in result.output
    save.assert_called_with("acc", "https://bo.example.test", refresh_token="ref")


def test_otp_option_skips_the_prompt(runner):
    result, sent, _ = _login(runner, [OK], args=("--otp", "654321"))
    assert result.exit_code == 0, result.output
    assert sent == [{"email": "me@example.test", "password": "pw", "otp": "654321"}]


def test_gives_up_after_three_wrong_codes(runner):
    result, sent, _ = _login(runner, [NEED, WRONG, WRONG, WRONG], stdin="1\n2\n3\n4\n")
    assert result.exit_code == 1
    assert [b.get("otp") for b in sent] == [None, "1", "2", "3"]


def test_a_wrong_password_is_not_asked_for_a_code(runner):
    bad = httpx.Response(401, json={"detail": "Invalid email or password"}, request=REQ)
    result, sent, _ = _login(runner, [bad])
    assert result.exit_code == 1 and len(sent) == 1
    assert "Invalid email or password" in result.output
