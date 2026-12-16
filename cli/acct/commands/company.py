from typing import Optional

import typer

from acct import config
from acct.api_client import api_get, api_patch, api_post
from acct.formatters import print_error, print_json, print_success, print_table

app = typer.Typer(help="Companies (legal entities) of the group, and which one commands act for")


def _companies() -> list[dict]:
    return api_get("/api/companies")


@app.command("list")
def list_companies() -> None:
    """Companies you belong to (group administrators also see the others)."""
    chosen = config.current_company()
    rows = []
    for c in _companies():
        mark = "*" if c["code"] == chosen else " "
        roles = ", ".join(c["roles"]) or "-  (not a member)"
        rows.append([mark, c["code"], c["name"], roles, "yes" if c["is_active"] else "no"])
    print_table("Companies", ["", "Code", "Name", "Your roles", "Active"], rows)
    # Inactive companies are left out of the automatic choice.
    if chosen is None and sum(1 for r in rows if not r[3].startswith("-") and r[4] == "yes") > 1:
        typer.echo("You belong to several companies: pass --company CODE, or run 'acct company use CODE'.")


@app.command()
def current() -> None:
    """The company commands act for now (from --company, ACCT_COMPANY, 'company use', or your only one)."""
    code, source = config.company_choice()
    typer.echo(f"Chosen: {code} (from {source})" if code else
               "Chosen: none (fine if you, or your API token, have only one company)", err=True)
    print_json(api_get("/api/companies/current"))


@app.command()
def use(
    code: Optional[str] = typer.Argument(None, help="Company code; omit with --clear"),
    clear: bool = typer.Option(False, "--clear", help="Forget the chosen company"),
) -> None:
    """Make this profile act for one company by default."""
    if clear or not code:
        if not clear:
            print_error("Give a company code, or --clear")
            raise typer.Exit(2)
        config.save_default_company(None)
        print_success(f"Profile '{config.current_profile()}' no longer has a default company")
        return
    code = code.strip().lower()
    match = next((c for c in _companies() if c["code"] == code), None)
    if match is None or not match["roles"]:
        print_error(f"You cannot act for company '{code}' (not a member, or outside your API token's "
                    "companies). See: acct company list")
        raise typer.Exit(1)
    if not match["is_active"]:
        print_error(f"Company '{code}' is inactive: nobody can act for it")
        raise typer.Exit(1)
    try:
        config.save_default_company(code)
    except config.ProfileError as e:
        print_error(str(e))
        raise typer.Exit(2)
    print_success(f"Profile '{config.current_profile()}' now acts for {code} ({match['name']})")


@app.command()
def create(
    code: str = typer.Option(..., "--code", help="Short handle, e.g. co9 (lowercase letters, digits, '-')"),
    name: str = typer.Option(..., "--name", help="Display name"),
    legal_name: Optional[str] = typer.Option(None, "--legal-name", help="Legal name on documents (default: --name)"),
    uen: Optional[str] = typer.Option(None, "--uen"),
    jurisdiction: str = typer.Option("SG", "--jurisdiction"),
    currency: Optional[str] = typer.Option(None, "--currency", help="Default currency, e.g. SGD"),
) -> None:
    """Create a company (group administrators). You become its superadmin."""
    data = api_post("/api/companies", json_data={
        "code": code, "name": name, "legal_name": legal_name, "uen": uen,
        "jurisdiction": jurisdiction, "default_currency": currency,
    })
    print_success(f"Company {data['code']} created ({data['name']}); you are its superadmin")
    typer.echo(f"Act for it with: acct --company {data['code']} ...  or  acct company use {data['code']}")
    mine = [c["code"] for c in _companies() if c["roles"] and c["code"] != data["code"]]
    if mine and not config.current_company():
        # Until now one company needed no choice; from here every command (and every
        # agent or script using your login or API tokens) must name one.
        typer.echo(
            f"Note: you now belong to {len(mine) + 1} companies, so commands without --company "
            f"stop working (API tokens keep their company filter). To keep working as before: "
            f"acct company use {mine[0]}",
            err=True,
        )


@app.command()
def update(
    code: str = typer.Argument(..., help="Company code"),
    name: Optional[str] = typer.Option(None, "--name"),
    new_code: Optional[str] = typer.Option(None, "--code", help="New code (memberships and API tokens keep working)"),
    active: Optional[bool] = typer.Option(None, "--active/--inactive", help="Deactivate: no one can act for it"),
) -> None:
    """Rename, change the code of, deactivate or reactivate a company (group administrators)."""
    body = {k: v for k, v in {"name": name, "code": new_code, "is_active": active}.items() if v is not None}
    if not body:
        print_error("Nothing to change: pass --name, --code or --active/--inactive")
        raise typer.Exit(2)
    data = api_patch(f"/api/companies/{code}", body)
    print_success(f"Company {data['code']}: {data['name']} ({'active' if data['is_active'] else 'inactive'})")
    if new_code and data["code"] != code.strip().lower():
        if config.saved_default_company() == code.strip().lower():
            config.save_default_company(data["code"])
            typer.echo(f"This profile's default company is now {data['code']}.")
        typer.echo(f"Anything else naming '{code}' (ACCT_COMPANY, scripts, other profiles, "
                   "INTEGRATIONS_COMPANY) must use the new code.", err=True)


@app.command("add-member")
def add_member(
    code: str = typer.Argument(..., help="Company code"),
    email: str = typer.Option(..., "--email", help="The user's email (yours included)"),
    role: Optional[str] = typer.Option(
        None, "--role", help="Role name, e.g. accountant, viewer, admin, superadmin "
        "(leave out with --reset-password to only reset a member's password)"
    ),
    name: Optional[str] = typer.Option(
        None, "--name", help="Create the user if they do not exist yet (asks for their initial password)"
    ),
    password: Optional[str] = typer.Option(None, "--password", help="Initial password for a new user"),
    existing: bool = typer.Option(
        False, "--existing", help="The account exists and is this person's own: add it as it is"
    ),
    reset_password: bool = typer.Option(
        False, "--reset-password", help="The account exists: set a new password first (and reactivate it)"
    ),
) -> None:
    """Give a user a role in a company (group administrators); --name creates a new user.

    Adding an account that already exists to another company needs --existing (it is this
    person's own) or --reset-password (set a new password: whoever created the account knew
    the old one). Company admins add brand-new people with: acct user invite
    """
    if role is None and not reset_password:
        print_error("--role is required (it may be left out only with --reset-password)")
        raise typer.Exit(1)
    body: dict = {"email": email}
    if role:
        body["role"] = role
    if name:
        body["name"] = name
    if name or reset_password:
        body["password"] = password or typer.prompt(
            "New password" if reset_password else "Initial password for the new user", hide_input=True
        )
    if existing:
        body["existing"] = True
    if reset_password:
        body["reset_password"] = True
    api_post(f"/api/companies/{code}/members", json_data=body)
    note = " (new account created)" if name else " (password reset)" if reset_password else ""
    if role:
        print_success(f"{email} is now {role} in {code}{note}")
    else:
        print_success(f"{email}'s password was reset; their other sessions and API tokens were ended")
