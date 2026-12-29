import shlex
from typing import Optional

import typer

from acct.api_client import api_delete, api_get, api_patch, api_post
from acct.formatters import print_json, print_success, print_table

app = typer.Typer(help="Payment method management")


@app.command()
def add(
    name: str = typer.Option(..., "--name", help="Payment method name"),
    nickname: Optional[str] = typer.Option(None, "--nickname", help="Human-friendly label"),
    type: str = typer.Option(..., "--type", help="bank_transfer, crypto, paynow"),
    currency: str = typer.Option(..., "--currency", help="Currency code"),
    bank_name: Optional[str] = typer.Option(None, "--bank-name", help="Bank name"),
    bank_account: Optional[str] = typer.Option(None, "--bank-account", help="Bank account number"),
    bank_swift: Optional[str] = typer.Option(None, "--bank-swift", help="SWIFT/BIC code"),
    wallet: Optional[str] = typer.Option(None, "--wallet", help="Wallet address"),
    chain: Optional[str] = typer.Option(None, "--chain", help="Chain ID"),
    uen: Optional[str] = typer.Option(None, "--uen", help="PayNow UEN number"),
    default: bool = typer.Option(False, "--default", help="Set as default for this currency"),
) -> None:
    """Register a payment method."""
    payload: dict = {
        "name": name,
        "type": type,
        "currency": currency,
        "is_default": default,
    }
    if nickname is not None:
        payload["nickname"] = nickname
    if bank_name is not None:
        payload["bank_name"] = bank_name
    if bank_account is not None:
        payload["bank_account_number"] = bank_account
    if bank_swift is not None:
        payload["bank_swift_code"] = bank_swift
    if wallet is not None:
        payload["wallet_address"] = wallet
    if chain is not None:
        payload["chain_id"] = chain
    if uen is not None:
        payload["uen_number"] = uen

    data = api_post("/api/payment-methods", json_data=payload)
    print_success(f"Payment method created: {data['id']}")
    print_json(data)


def _account_key(number: Optional[str]) -> str:
    return "".join(ch for ch in number or "" if ch.isalnum()).upper()


@app.command(name="import")
def import_method(
    provider: str = typer.Argument(..., help="Provider name, e.g. airwallex"),
    currency: str = typer.Option(..., "--currency", help="Currency you want to be paid in"),
    account: Optional[str] = typer.Option(
        None, "--account", help="Provider's account ID, when several accounts take this currency"
    ),
    name: Optional[str] = typer.Option(None, "--name", help="Payment method name [default: 'Airwallex SGD' style]"),
    nickname: Optional[str] = typer.Option(None, "--nickname", help="Label shown on the invoice"),
    default: bool = typer.Option(False, "--default", help="Set as default for this currency"),
    yes: bool = typer.Option(False, "--yes", help="Register even if invoices would lack a SWIFT code"),
) -> None:
    """Register a payment method from a provider's bank details, without typing them."""
    currency = currency.upper()
    found = api_get(f"/api/integrations/{provider}/receiving-accounts", params={"currency": currency})["items"]
    if account:
        found = [a for a in found if a["provider_account_id"] == account]
    if not found:
        typer.echo(f"No active {provider} account receives {currency}" + (f" with ID {account}" if account else ""), err=True)
        raise typer.Exit(1)
    if len(found) > 1:
        print_table(
            f"{provider} accounts receiving {currency}",
            ["ID", "Nickname", "Bank", "Account", "Country"],
            [
                [a["provider_account_id"], a.get("nickname") or "", a["bank_name"], a["account_number"],
                 a.get("country_code") or ""]
                for a in found
            ],
        )
        typer.echo("Several accounts match: choose one with --account ID", err=True)
        raise typer.Exit(1)

    details = found[0]
    payload = {
        "name": name or f"{provider.capitalize()} {currency}",
        "type": "bank_transfer",
        "currency": currency,
        "bank_name": details["bank_name"],
        "bank_account_number": details["account_number"],
        "is_default": default,
    }
    if details.get("swift_code"):
        payload["bank_swift_code"] = details["swift_code"]
    if nickname is not None:
        payload["nickname"] = nickname

    for method in api_get("/api/payment-methods"):
        if method["currency"] == currency and _account_key(method.get("bank_account_number")) == _account_key(
            details["account_number"]
        ):
            _report_existing(method, payload, name_given=name is not None)
            return

    typer.echo(f"Account holder at {provider}: {details['account_name']} (invoices print the company's legal name)", err=True)
    if details.get("transfer_methods") == ["LOCAL"]:
        typer.echo(f"This account takes {currency} by local transfer only: a payer abroad may not be able to use it", err=True)
    if details.get("routing_codes"):
        codes = ", ".join(f"{k} {'/'.join(v)}" for k, v in details["routing_codes"].items())
        typer.echo(f"Not shown on invoices, a payer using a local transfer may need: {codes}", err=True)
    if not details.get("swift_code") and not yes:
        typer.echo("No SWIFT code, so an invoice may not tell the payer enough. Pass --yes to register it anyway", err=True)
        raise typer.Exit(1)

    data = api_post("/api/payment-methods", json_data=payload)
    print_success(f"Payment method created: {data['id']}")
    print_json(data)


def _report_existing(method: dict, wanted: dict, name_given: bool) -> None:
    """The account is registered: never change it silently, but say what differs."""
    flags = {"bank_name": "--bank-name", "bank_swift_code": "--bank-swift", "nickname": "--nickname"}
    if name_given:
        flags["name"] = "--name"
    changes = [f"{flag} {shlex.quote(wanted[key])}" for key, flag in flags.items()
               if key in wanted and wanted[key] != method.get(key)]
    if wanted["is_default"] and not method.get("is_default"):
        changes.append("--default")
    if not changes:
        print_success(f"Already registered: {method['id']} ({method['name']}). Nothing changed.")
        return
    typer.echo(f"Already registered as {method['id']} ({method['name']}), with different details. To update it:", err=True)
    typer.echo(f"  acct payment-method update {method['id']} {' '.join(changes)}", err=True)
    raise typer.Exit(1)


@app.command(name="list")
def list_methods() -> None:
    """List payment methods."""
    data = api_get("/api/payment-methods")
    items = data if isinstance(data, list) else data.get("items", [])
    print_table(
        "Payment Methods",
        ["ID", "Name", "Nickname", "Type", "Currency", "Default", "Active"],
        [
            [
                m.get("id", ""),
                m.get("name", ""),
                m.get("nickname", "") or "",
                m.get("type", ""),
                m.get("currency", ""),
                "yes" if m.get("is_default") else "no",
                "yes" if m.get("is_active") else "no",
            ]
            for m in items
        ],
    )


@app.command()
def show(method_id: str = typer.Argument(..., help="Payment method ID")) -> None:
    """Show payment method details."""
    data = api_get(f"/api/payment-methods/{method_id}")
    print_json(data)


@app.command()
def update(
    method_id: str = typer.Argument(..., help="Payment method ID"),
    name: Optional[str] = typer.Option(None, "--name"),
    nickname: Optional[str] = typer.Option(None, "--nickname"),
    type: Optional[str] = typer.Option(None, "--type"),
    currency: Optional[str] = typer.Option(None, "--currency"),
    bank_name: Optional[str] = typer.Option(None, "--bank-name"),
    bank_account: Optional[str] = typer.Option(None, "--bank-account"),
    bank_swift: Optional[str] = typer.Option(None, "--bank-swift"),
    wallet: Optional[str] = typer.Option(None, "--wallet"),
    chain: Optional[str] = typer.Option(None, "--chain"),
    uen: Optional[str] = typer.Option(None, "--uen"),
    default: Optional[bool] = typer.Option(None, "--default"),
) -> None:
    """Update a payment method."""
    field_map = {
        "name": name, "nickname": nickname, "type": type, "currency": currency,
        "bank_name": bank_name, "bank_account_number": bank_account,
        "bank_swift_code": bank_swift, "wallet_address": wallet,
        "chain_id": chain, "uen_number": uen, "is_default": default,
    }
    payload = {k: v for k, v in field_map.items() if v is not None}
    if not payload:
        typer.echo("No options provided. Use --help to see available options.")
        raise typer.Exit(1)
    data = api_patch(f"/api/payment-methods/{method_id}", json_data=payload)
    print_success("Payment method updated")
    print_json(data)


@app.command()
def deactivate(method_id: str = typer.Argument(..., help="Payment method ID")) -> None:
    """Deactivate a payment method."""
    api_delete(f"/api/payment-methods/{method_id}")
    print_success(f"Payment method {method_id} deactivated")
