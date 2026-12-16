"""Choosing the company (legal entity) commands act for."""
import json
from unittest.mock import patch

import pytest

import acct.api_client as api_client
import acct.config as config
from acct.main import app

SERVER = "https://backoffice.example.com"
COMPANIES = [
    {"code": "co1", "name": "Alpha", "roles": ["accountant"], "is_active": True},
    {"code": "co3", "name": "Gamma", "roles": ["viewer"], "is_active": True},
    {"code": "co9", "name": "Not mine", "roles": [], "is_active": True},
]


@pytest.fixture(autouse=True)
def _isolated(mock_credentials, monkeypatch):
    monkeypatch.delenv("ACCT_PROFILE", raising=False)
    monkeypatch.delenv("ACCT_COMPANY", raising=False)
    monkeypatch.setattr(config, "_active_profile", None)
    monkeypatch.setattr(config, "_active_company", None)
    monkeypatch.setattr(api_client, "_announced", False)
    config.save_credentials("tok", SERVER)
    yield mock_credentials


def _saved():
    return json.loads(config.credentials_file().read_text())


def test_no_company_chosen_sends_no_header():
    # One company: the server picks it; nothing to configure.
    assert config.current_company() is None
    assert "X-Company" not in api_client.get_client().headers


def test_company_option_sets_the_header(runner):
    with patch("acct.commands.company.api_get", return_value={"code": "co3"}) as get:
        def check(path):
            assert api_client.get_client().headers["X-Company"] == "co3"
            return {"code": "co3"}
        get.side_effect = check
        result = runner.invoke(app, ["--company", "CO3", "company", "current"])
    assert result.exit_code == 0, result.output


def test_env_variable_selects_the_company(monkeypatch):
    monkeypatch.setenv("ACCT_COMPANY", "co1")
    assert api_client.get_client().headers["X-Company"] == "co1"


def test_use_saves_a_default_for_the_profile(runner):
    with patch("acct.commands.company.api_get", return_value=COMPANIES):
        result = runner.invoke(app, ["company", "use", "co3"])
    assert result.exit_code == 0, result.output
    assert _saved()["company"] == "co3"
    assert api_client.get_client().headers["X-Company"] == "co3"

    # Logging in again to the same server keeps it; another server forgets it.
    config.save_credentials("tok2", SERVER)
    assert config.current_company() == "co3"
    config.save_credentials("tok3", "http://localhost:8000")
    assert config.current_company() is None


def test_use_refuses_a_company_you_do_not_belong_to(runner):
    with patch("acct.commands.company.api_get", return_value=COMPANIES):
        result = runner.invoke(app, ["company", "use", "co9"])
    assert result.exit_code == 1
    assert "company" not in _saved()


def test_use_clear_forgets_the_default(runner):
    config.save_default_company("co1")
    result = runner.invoke(app, ["company", "use", "--clear"])
    assert result.exit_code == 0, result.output
    assert config.current_company() is None


def test_invalid_company_code_is_rejected(runner):
    result = runner.invoke(app, ["--company", "co 3!", "company", "current"])
    assert result.exit_code == 2


def test_changes_name_the_company_on_stderr(capsys):
    config.set_company("co1")

    class _Resp:
        status_code = 200
        headers: dict = {}

    class _Client:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, path, **kw):
            return _Resp()

        def get(self, path, **kw):
            return _Resp()

    with patch("acct.api_client.get_client", return_value=_Client()):
        api_client._request("get", "/api/clients")
        assert "[company: co1]" not in capsys.readouterr().err
        api_client._request("post", "/api/clients")
        assert "[company: co1]" in capsys.readouterr().err


def test_use_refuses_an_inactive_company(runner):
    inactive = [{**COMPANIES[0], "is_active": False}]
    with patch("acct.commands.company.api_get", return_value=inactive):
        result = runner.invoke(app, ["company", "use", "co1"])
    assert result.exit_code == 1
    assert "company" not in _saved()


def test_a_stale_choice_says_where_it_came_from(capsys):
    import httpx
    import typer

    config.save_default_company("co3")
    resp = httpx.Response(403, json={"detail": "No access to company 'co3'"})
    with pytest.raises(typer.Exit):
        api_client._handle_error(resp)
    err = capsys.readouterr().err
    assert "profile 'default' default" in err and "acct company use --clear" in err

    config.set_company("co1")
    resp = httpx.Response(403, json={"detail": "No access to company 'co1'"})
    with pytest.raises(typer.Exit):
        api_client._handle_error(resp)
    assert "came from --company" in capsys.readouterr().err


def test_account_calls_do_not_claim_a_company(capsys):
    config.set_company("co1")
    api_client._announce_company("post", "/api/companies")
    api_client._announce_company("post", "/api/auth/login")
    assert "[company:" not in capsys.readouterr().err
    api_client._announce_company("post", "/api/invoices")
    assert "[company: co1]" in capsys.readouterr().err


def test_create_warns_when_you_now_belong_to_several(runner):
    created = {"code": "co5", "name": "Five", "roles": ["superadmin"], "is_active": True}
    with patch("acct.commands.company.api_post", return_value=created), \
         patch("acct.commands.company.api_get", return_value=[COMPANIES[0], created]):
        result = runner.invoke(app, ["company", "create", "--code", "co5", "--name", "Five"])
    assert result.exit_code == 0, result.output
    assert "acct company use co1" in result.output


def test_add_member_can_create_a_user(runner):
    with patch("acct.commands.company.api_post", return_value={}) as post:
        result = runner.invoke(
            app, ["company", "add-member", "co1", "--email", "new@x.com", "--role", "accountant", "--name", "New"],
            input="password123\n",
        )
    assert result.exit_code == 0, result.output
    assert post.call_args.kwargs["json_data"] == {
        "email": "new@x.com", "role": "accountant", "name": "New", "password": "password123",
    }


def test_create_token_names_its_companies(runner):
    created = {"name": "agent", "companies": ["co1", "co3"], "token": "t", "id": "x", "created_at": "now"}
    with patch("acct.commands.auth.api_post", return_value=created) as post:
        result = runner.invoke(
            app, ["auth", "create-token", "--name", "agent", "--company", "co1", "--company", "co3"]
        )
    assert result.exit_code == 0, result.output
    assert post.call_args.kwargs["json_data"] == {"name": "agent", "companies": ["co1", "co3"]}
    assert "companies: co1, co3" in result.output

    # Without --company: the chosen company, else none (the server uses your only one).
    with patch("acct.commands.auth.api_post", return_value={**created, "companies": ["co1"]}) as post:
        runner.invoke(app, ["auth", "create-token", "--name", "agent"])
    assert post.call_args.kwargs["json_data"] == {"name": "agent"}
    with patch("acct.commands.auth.api_post", return_value={**created, "companies": ["co3"]}) as post:
        runner.invoke(app, ["--company", "co3", "auth", "create-token", "--name", "agent"])
    assert post.call_args.kwargs["json_data"] == {"name": "agent", "companies": ["co3"]}


def test_code_change_moves_the_profile_default(runner):
    config.save_default_company("co1")
    with patch("acct.commands.company.api_patch",
               return_value={"code": "alpha", "name": "Alpha", "is_active": True}) as patch_:
        result = runner.invoke(app, ["company", "update", "co1", "--code", "alpha"])
    assert result.exit_code == 0, result.output
    assert patch_.call_args.args[1] == {"code": "alpha"}
    assert config.current_company() == "alpha"


def test_login_keeps_the_profile_default_when_a_stale_code_comes_from_elsewhere(monkeypatch, capsys):
    from acct.commands import auth

    config.save_default_company("co1")
    monkeypatch.setenv("ACCT_COMPANY", "co3")
    with patch("acct.commands.auth.api_get", return_value={"companies": [{"code": "co1", "name": "Alpha"}]}):
        auth._company_hint()
    assert _saved()["company"] == "co1"
    assert "from ACCT_COMPANY" in capsys.readouterr().err

    monkeypatch.delenv("ACCT_COMPANY")
    config.save_default_company("gone")
    with patch("acct.commands.auth.api_get", return_value={"companies": [{"code": "co1", "name": "Alpha"}]}):
        auth._company_hint()
    assert "company" not in _saved()


def test_acct_company_env_is_named_as_its_source(runner, monkeypatch):
    monkeypatch.setenv("ACCT_COMPANY", "co3")
    with patch("acct.commands.company.api_get", return_value={"companies": []}):
        runner.invoke(app, ["company", "current"])
    assert config.company_choice() == ("co3", "ACCT_COMPANY")


def test_invalid_acct_company_is_a_clean_error(runner, monkeypatch):
    monkeypatch.setenv("ACCT_COMPANY", "Bad Co")
    result = runner.invoke(app, ["company", "current"])
    assert result.exit_code == 2
    assert "Invalid company code" in result.output and "Traceback" not in result.output


def test_code_change_moves_the_saved_default_even_when_overridden(runner, monkeypatch):
    config.save_default_company("co1")
    monkeypatch.setenv("ACCT_COMPANY", "co2")
    with patch("acct.commands.company.api_patch",
               return_value={"code": "alpha", "name": "Alpha", "is_active": True}):
        result = runner.invoke(app, ["company", "update", "CO1", "--code", "alpha"])
    assert result.exit_code == 0, result.output
    assert config.saved_default_company() == "alpha"


def test_a_broken_saved_default_does_not_block_clearing_it(runner):
    creds = _saved()
    creds["company"] = "Old Co"
    config._write(creds)
    result = runner.invoke(app, ["company", "use", "--clear"])
    assert result.exit_code == 0, result.output
    assert "company" not in _saved()


def test_add_member_existing_and_reset_password(runner):
    with patch("acct.commands.company.api_post", return_value={}) as post:
        result = runner.invoke(app, ["company", "add-member", "co2", "--email", "a@x.com", "--role", "viewer", "--existing"])
        assert result.exit_code == 0, result.output
        assert post.call_args.kwargs["json_data"] == {"email": "a@x.com", "role": "viewer", "existing": True}
        result = runner.invoke(app, ["company", "add-member", "co2", "--email", "a@x.com", "--role", "viewer",
                                     "--reset-password", "--password", "NewPassw0rd!"])
        assert result.exit_code == 0, result.output
        assert post.call_args.kwargs["json_data"] == {
            "email": "a@x.com", "role": "viewer", "password": "NewPassw0rd!", "reset_password": True}
        assert "(password reset)" in result.output
        # Reset only: no role is granted.
        result = runner.invoke(app, ["company", "add-member", "co2", "--email", "a@x.com",
                                     "--reset-password", "--password", "NewPassw0rd!"])
        assert result.exit_code == 0, result.output
        assert "role" not in post.call_args.kwargs["json_data"]
        result = runner.invoke(app, ["company", "add-member", "co2", "--email", "a@x.com"])
        assert result.exit_code == 1 and "--role is required" in result.output


def test_change_password_keeps_this_profile_logged_in(runner):
    with patch("acct.commands.auth.api_post",
               return_value={"access_token": "new-access", "refresh_token": "new-refresh"}) as post:
        result = runner.invoke(app, ["auth", "change-password"], input="old\nNewPassw0rd1\nNewPassw0rd1\n")
    assert result.exit_code == 0, result.output
    assert post.call_args.kwargs["json_data"] == {"current_password": "old", "new_password": "NewPassw0rd1"}
    assert _saved()["token"] == "new-access" and _saved()["refresh_token"] == "new-refresh"
