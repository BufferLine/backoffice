
import typer

from acct.api_client import api_delete, api_get, api_post
from acct import config
from acct.config import clear_credentials, get_api_url, save_credentials
from acct.formatters import print_json, print_success, print_table, print_error

app = typer.Typer(help="Authentication commands")


def _company_hint() -> None:
    """After login: say which company commands act for, or that one must be chosen."""
    try:
        me = api_get("/api/auth/me")
    except (Exception, SystemExit):
        return
    companies = me.get("companies") or []
    codes = [c["code"] for c in companies]
    chosen, source = config.company_choice()
    if chosen and chosen not in codes:
        if source and source.startswith("profile"):
            config.save_default_company(None)  # a stale default of this profile: forget it
        else:
            typer.echo(f"Note: company '{chosen}' (from {source}) is not one of yours here; "
                       "commands will fail until you change it.", err=True)
        chosen = None
    if len(codes) == 1:
        typer.echo(f"Company: {codes[0]} ({companies[0]['name']})")
    elif len(codes) > 1:
        if chosen:
            typer.echo(f"Acting for company {chosen}. Your companies: {', '.join(codes)}")
        else:
            typer.echo(
                f"You belong to {len(codes)} companies: {', '.join(codes)}. "
                "Pass --company CODE on each command, or run 'acct company use CODE'."
            )


@app.command()
def login(
    email: str = typer.Option(None, help="Email address"),
    password: str = typer.Option(None, help="Password", hide_input=True),
    token: str = typer.Option(None, help="API token (alternative to email/password)"),
    api_url: str = typer.Option("http://localhost:8000", help="API base URL"),
    replace: bool = typer.Option(False, "--replace", help="Point this profile at --api-url even if it is logged in elsewhere"),
) -> None:
    """Login with email/password or API token."""
    try:
        config.check_login_target(api_url, replace)
    except config.ProfileError as e:
        print_error(str(e))
        raise typer.Exit(1)
    where = f" (profile: {config.current_profile()}, {api_url})"
    if token:
        save_credentials(token, api_url)
        # Verify the token works
        data = api_get("/api/auth/me")
        print_success(f"Logged in as {data['email']} (via API token){where}")
        _company_hint()
    elif email and password:
        save_credentials("", api_url)
        resp = api_post("/api/auth/login", json_data={"email": email, "password": password})
        access_token = resp.get("access_token", "")
        refresh_token = resp.get("refresh_token")
        save_credentials(access_token, api_url, refresh_token=refresh_token)
        print_success(f"Logged in as {email}{where}")
        _company_hint()
    else:
        # Interactive prompts
        if not email:
            email = typer.prompt("Email")
        if not password:
            password = typer.prompt("Password", hide_input=True)
        save_credentials("", api_url)
        resp = api_post("/api/auth/login", json_data={"email": email, "password": password})
        access_token = resp.get("access_token", "")
        refresh_token = resp.get("refresh_token")
        save_credentials(access_token, api_url, refresh_token=refresh_token)
        print_success(f"Logged in as {email}{where}")
        _company_hint()


@app.command()
def logout() -> None:
    """Logout and remove stored credentials."""
    clear_credentials()
    print_success("Logged out")


@app.command()
def whoami() -> None:
    """Show current user info."""
    company = config.current_company() or "(none chosen)"
    typer.echo(f"Profile: {config.current_profile()} · Server: {get_api_url()} · Company: {company}", err=True)
    data = api_get("/api/auth/me")
    print_json(data)


@app.command("create-token")
def create_token(
    name: str = typer.Option(..., help="Token name"),
    companies: list[str] = typer.Option(
        None, "--company",
        help="Company the token may act for; repeat for several. Default: your only company "
             "(or the one chosen with acct --company / acct company use).",
    ),
) -> None:
    """Create an API token for CLI or automation use, limited to the companies you name."""
    body: dict = {"name": name}
    chosen = list(companies or []) or ([config.current_company()] if config.current_company() else [])
    if chosen:
        body["companies"] = chosen
    resp = api_post("/api/auth/api-tokens", json_data=body)
    print_success(f"API token created: {resp['name']} (companies: {', '.join(resp['companies'])})")
    typer.echo(f"\nToken: {resp['token']}")
    typer.echo("\nSave this token — it won't be shown again.")
    typer.echo(f"Log in with it in the agent's own profile (keeps yours): "
               f"acct --profile <agent> login --token <token> --api-url {get_api_url()}")


@app.command("list-tokens")
def list_tokens() -> None:
    """List your API tokens."""
    data = api_get("/api/auth/api-tokens")
    if not data:
        typer.echo("No API tokens found.")
        return
    columns = ["ID", "Name", "Companies", "Last Used", "Expires", "Created"]
    rows = [
        [t["id"], t["name"], ", ".join(t.get("companies") or []), t.get("last_used_at") or "-",
         t.get("expires_at") or "never", t["created_at"]]
        for t in data
    ]
    print_table("API Tokens", columns, rows)


@app.command("revoke-token")
def revoke_token(
    token_id: str = typer.Argument(..., help="Token ID to revoke"),
) -> None:
    """Revoke an API token."""
    api_delete(f"/api/auth/api-tokens/{token_id}")
    print_success(f"Token {token_id} revoked")


@app.command("change-password")
def change_password() -> None:
    """Change your password. Every other session and API token of yours stops working.

    Do this first in an account someone else created for you: they chose its password.
    """
    current = typer.prompt("Current password", hide_input=True)
    new = typer.prompt("New password", hide_input=True, confirmation_prompt=True)
    data = api_post("/api/auth/password", json_data={"current_password": current, "new_password": new})
    save_credentials(data["access_token"], get_api_url(), refresh_token=data.get("refresh_token"))
    print_success("Password changed. Your other sessions and API tokens no longer work; this profile stays logged in.")
