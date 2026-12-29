"""acct payment-method import: register a provider's bank account without typing its details."""
from unittest.mock import patch

from acct.main import app

ACCOUNT = {"provider_account_id": "ga_1", "currency": "SGD", "account_name": "Example", "account_number": "8888-8888",
           "bank_name": "Example Bank", "swift_code": "EXAMSGSG", "country_code": "SG", "nickname": None,
           "transfer_methods": ["LOCAL"], "routing_codes": {"bank_code": ["1234"]}}

EXISTING = {"id": "pm0", "name": "Mine", "currency": "SGD", "bank_account_number": "88888888",
            "bank_name": "Example Bank", "bank_swift_code": "EXAMSGSG", "is_default": False}


def _run(runner, accounts, methods=(), *args):
    def get(path, params=None):
        return list(methods) if path == "/api/payment-methods" else {"items": accounts}

    with patch("acct.commands.payment_method.api_get", side_effect=get), \
         patch("acct.commands.payment_method.api_post", return_value={"id": "pm1"}) as post:
        result = runner.invoke(app, ["payment-method", "import", "airwallex", "--currency", "sgd", *args])
    return result, post


def test_registers_the_provider_details(runner):
    result, post = _run(runner, [ACCOUNT])
    assert result.exit_code == 0, result.output
    assert post.call_args.kwargs["json_data"] == {
        "name": "Airwallex SGD", "type": "bank_transfer", "currency": "SGD", "bank_name": "Example Bank",
        "bank_account_number": "8888-8888", "bank_swift_code": "EXAMSGSG", "is_default": False,
    }
    assert "bank_code 1234" in result.output and "local transfer only" in result.output


def test_existing_account_is_not_registered_twice(runner):
    result, post = _run(runner, [ACCOUNT], [EXISTING])
    assert result.exit_code == 0 and "pm0" in result.output
    post.assert_not_called()


def test_existing_account_with_other_details_says_how_to_update(runner):
    result, post = _run(runner, [ACCOUNT], [{**EXISTING, "bank_swift_code": "WRONG"}], "--default")
    assert result.exit_code == 1
    assert "update pm0 --bank-swift EXAMSGSG --default" in result.output
    post.assert_not_called()


def test_no_swift_code_needs_yes(runner):
    account = {**ACCOUNT, "swift_code": None}
    result, post = _run(runner, [account])
    assert result.exit_code == 1 and "--yes" in result.output
    post.assert_not_called()

    result, post = _run(runner, [account], (), "--yes")
    assert result.exit_code == 0, result.output
    assert "bank_swift_code" not in post.call_args.kwargs["json_data"]


def test_same_number_in_another_currency_is_registered(runner):
    existing = {"id": "pm0", "name": "Mine", "currency": "USD", "bank_account_number": "88888888"}
    _, post = _run(runner, [ACCOUNT], [existing])
    post.assert_called_once()


def test_several_accounts_need_a_choice(runner):
    accounts = [ACCOUNT, {**ACCOUNT, "provider_account_id": "ga_2", "account_number": "999"}]
    result, post = _run(runner, accounts)
    assert result.exit_code == 1 and "--account" in result.output
    post.assert_not_called()

    result, post = _run(runner, accounts, (), "--account", "ga_2")
    assert result.exit_code == 0, result.output
    assert post.call_args.kwargs["json_data"]["bank_account_number"] == "999"


def test_no_account_for_the_currency(runner):
    result, post = _run(runner, [])
    assert result.exit_code == 1 and "receives SGD" in result.output
    post.assert_not_called()
