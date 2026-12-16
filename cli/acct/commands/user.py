from typing import Optional

import typer

from acct.api_client import api_delete, api_get, api_post
from acct.formatters import print_error, print_success, print_table

app = typer.Typer(help="People of the company you act for (needs admin:manage_users / admin:manage_roles)")


def _role_id(name: str) -> str:
    roles = api_get("/api/users/roles")
    match = next((r for r in roles if r["name"] == name), None)
    if match is None:
        print_error(f"No role '{name}'. Roles: {', '.join(r['name'] for r in roles)}")
        raise typer.Exit(2)
    return match["id"]


def _user(email: str) -> dict:
    match = next((u for u in api_get("/api/users") if u["email"].lower() == email.lower()), None)
    if match is None:
        print_error(f"{email} is not a member of this company. See: acct user list")
        raise typer.Exit(1)
    return match


@app.command("list")
def list_users() -> None:
    """Members of this company and their roles here."""
    rows = [
        [u["email"], u["name"], ", ".join(r["name"] for r in u["roles"]) or "-", "yes" if u["is_active"] else "no"]
        for u in api_get("/api/users")
    ]
    print_table("Members", ["Email", "Name", "Roles", "Active"], rows)


@app.command()
def roles() -> None:
    """The roles that can be given."""
    print_table("Roles", ["Name", "Description"], [[r["name"], r["description"] or ""] for r in api_get("/api/users/roles")])


@app.command()
def invite(
    email: str = typer.Option(..., "--email"),
    name: str = typer.Option(..., "--name"),
    role: str = typer.Option(..., "--role", help="Role in this company, e.g. accountant, viewer"),
    password: Optional[str] = typer.Option(None, "--password", help="Initial password (asked if omitted)"),
) -> None:
    """Create a new user who joins this company with a role.

    Someone who already works for another company of the group is added by a group
    administrator: acct company add-member CODE --email ... --role ...
    """
    body = {
        "email": email, "name": name, "role_id": _role_id(role),
        "password": password or typer.prompt("Initial password", hide_input=True),
    }
    api_post("/api/users/invite", json_data=body)
    print_success(f"{email} joined as {role}")


@app.command("reset-2fa")
def reset_two_factor(email: str = typer.Option(..., "--email")) -> None:
    """Turn off someone's two-factor authentication (they lost their phone and recovery codes).
    Check it is really them asking first: they then sign in with the password alone."""
    api_post(f"/api/users/{_user(email)['id']}/2fa/reset")
    print_success(f"Two-factor authentication is off for {email}; ask them to turn it on again (web Settings)")


@app.command()
def grant(
    email: str = typer.Option(..., "--email"),
    role: str = typer.Option(..., "--role"),
) -> None:
    """Give a member of this company another role here."""
    api_post(f"/api/users/{_user(email)['id']}/roles", json_data={"role_id": _role_id(role)})
    print_success(f"{email} now has {role} here")


@app.command()
def revoke(
    email: str = typer.Option(..., "--email"),
    role: Optional[str] = typer.Option(None, "--role", help="Omit to remove every role: they leave this company"),
) -> None:
    """Take a role away here; without --role, remove the person from this company."""
    user = _user(email)
    roles = [r for r in user["roles"] if role is None or r["name"] == role]
    if not roles:
        print_error(f"{email} does not have role '{role}' here")
        raise typer.Exit(1)
    last = None
    for r in roles:
        last = api_delete(f"/api/users/{user['id']}/roles/{r['id']}")
    print_success(f"{email}: removed {', '.join(r['name'] for r in roles)}"
                  + ("" if role else " (no longer a member of this company)"))
    if isinstance(last, dict) and last.get("is_active") is False:
        typer.echo("Their account belongs to no company now, so it was deactivated "
                   "(a group administrator can bring it back: acct company add-member ... --reset-password).")
