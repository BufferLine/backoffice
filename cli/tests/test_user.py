"""acct user: a company admin manages the people of the company they act for."""
from unittest.mock import patch

from acct.main import app

ROLES = [{"id": "r-acc", "name": "accountant", "description": None}, {"id": "r-view", "name": "viewer", "description": None}]
MEMBERS = [{"id": "u1", "email": "a@x.com", "name": "A", "is_active": True,
            "roles": [{"id": "r-acc", "name": "accountant"}, {"id": "r-view", "name": "viewer"}]}]


def _get(path, params=None):
    return ROLES if path == "/api/users/roles" else MEMBERS


def test_invite_sends_the_role_id(runner):
    with patch("acct.commands.user.api_get", side_effect=_get), \
         patch("acct.commands.user.api_post", return_value={}) as post:
        result = runner.invoke(app, ["user", "invite", "--email", "n@x.com", "--name", "N", "--role", "viewer",
                                     "--password", "password123"])
    assert result.exit_code == 0, result.output
    assert post.call_args.kwargs["json_data"]["role_id"] == "r-view"


def test_unknown_role_lists_the_roles(runner):
    with patch("acct.commands.user.api_get", side_effect=_get):
        result = runner.invoke(app, ["user", "grant", "--email", "a@x.com", "--role", "boss"])
    assert result.exit_code == 2 and "accountant, viewer" in result.output


def test_revoke_without_role_removes_the_member(runner):
    with patch("acct.commands.user.api_get", side_effect=_get), \
         patch("acct.commands.user.api_delete", return_value={}) as delete:
        result = runner.invoke(app, ["user", "revoke", "--email", "A@x.com"])
    assert result.exit_code == 0, result.output
    assert [c.args[0] for c in delete.call_args_list] == ["/api/users/u1/roles/r-acc", "/api/users/u1/roles/r-view"]
    assert "no longer a member" in result.output


def test_unknown_member_is_refused(runner):
    with patch("acct.commands.user.api_get", side_effect=_get):
        result = runner.invoke(app, ["user", "grant", "--email", "z@x.com", "--role", "viewer"])
    assert result.exit_code == 1
