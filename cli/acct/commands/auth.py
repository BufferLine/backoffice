
import socket
import time
import webbrowser
from typing import Optional
from urllib.parse import urlparse

import httpx
import typer

from acct.api_client import _handle_error, _request, api_delete, api_get, api_post
from acct import config
from acct.config import clear_credentials, get_api_url, save_credentials
from acct.formatters import print_json, print_success, print_table, print_error
from acct.commands.feedback import HIDDEN_CHARS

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


def browser_login(api_url: str, open_browser: bool = True) -> dict:
    """Sign in through the web: show a link and a code, wait until they are approved in a browser.

    Returns the tokens. The CLI never sees a password, so an AI agent can run this and only pass
    the link on. Exits with a message if the code is denied or expires.
    """
    base = api_url.rstrip("/")
    client_name = f"acct on {socket.gethostname()}"[:100]
    try:
        resp = httpx.post(f"{base}/api/auth/device", json={"client_name": client_name}, timeout=30)
    except httpx.HTTPError as e:
        print_error(f"Could not reach {base}: {e}")
        raise typer.Exit(1)
    if resp.status_code in (404, 405):
        print_error("This server has no browser login (it runs a release older than 0.3.0). "
                    f"Log in with your password: acct login --email <your email> --api-url {api_url}")
        raise typer.Exit(1)
    if resp.status_code != 200:
        print_error(f"Could not start the login: {resp.status_code} {resp.text[:200]}")
        raise typer.Exit(1)
    started = resp.json()
    # From the server: no control characters on the terminal.
    link = HIDDEN_CHARS.sub("", str(started["verification_uri_complete"]))
    user_code = HIDDEN_CHARS.sub("", str(started["user_code"]))
    typer.echo("To log in, open this link in a browser, sign in, and approve the code:\n")
    typer.echo(f"  {link}\n")
    typer.echo(f"  Code: {user_code}  (check that the page shows the same code)\n")
    parsed = urlparse(link)
    if parsed.scheme not in ("http", "https") or parsed.hostname != urlparse(base).hostname:
        open_browser = False  # only a web page on the server's own host
    if open_browser:
        try:
            webbrowser.open(link)
        except Exception:
            pass
    minutes = max(1, started["expires_in"] // 60)
    typer.echo(f"Waiting for approval (up to {minutes} minutes)...", err=True)

    interval = started.get("interval", 5)
    deadline = time.monotonic() + started["expires_in"] + interval
    while time.monotonic() < deadline:
        time.sleep(interval)
        try:
            poll = httpx.post(f"{base}/api/auth/device/token", json={"device_code": started["device_code"]}, timeout=30)
        except httpx.HTTPError:
            continue  # a blip: try again at the next interval
        if poll.status_code == 200:
            return poll.json()
        if poll.status_code == 202:
            continue
        if poll.status_code == 429 or poll.status_code >= 500:
            interval = min(interval + 5, 30)
            continue
        try:
            detail = poll.json().get("detail", poll.text)
        except ValueError:
            detail = poll.text
        print_error(str(detail))
        raise typer.Exit(1)
    print_error("The code expired before it was approved: run acct login again.")
    raise typer.Exit(1)


def password_login(email: str, password: str, otp: str | None = None) -> dict:
    """POST /api/auth/login; asks for the two-factor code if the account has 2FA on."""
    body = {"email": email, "password": password}
    if otp:
        body["otp"] = otp
    tries = 0
    while True:
        resp = _request("post", "/api/auth/login", json=body)
        if resp.status_code != 401 or resp.headers.get("x-two-factor") != "required":
            _handle_error(resp)
            return resp.json()
        if "otp" in body:
            print_error(resp.json().get("detail", "Wrong two-factor code"))
        tries += 1
        if tries > 3:
            raise typer.Exit(1)
        body["otp"] = typer.prompt("Code from your authenticator app (or a recovery code)")


@app.command()
def login(
    email: str = typer.Option(None, help="Email address (then asks for the password, instead of the browser)"),
    password: str = typer.Option(None, help="Password", hide_input=True),
    token: str = typer.Option(None, help="API token (alternative to email/password)"),
    api_url: Optional[str] = typer.Option(
        None, help="API base URL (default: the server this profile last logged in to, else http://localhost:8000)"),
    replace: bool = typer.Option(False, "--replace", help="Point this profile at --api-url even if it is logged in elsewhere"),
    open_browser: bool = typer.Option(True, "--browser/--no-browser",
                                      help="Open the login link in a browser (it is always printed)"),
    otp: str = typer.Option(None, "--otp", help="Two-factor code (asked for when the account needs one)"),
) -> None:
    """Log in. With no email or token: in the browser (a link and a code to approve, like gh)."""
    if password and not email:
        print_error("--password needs --email (or log in in the browser: acct login --api-url URL)")
        raise typer.Exit(2)
    api_url = api_url or get_api_url()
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
        resp = password_login(email, password, otp)
        access_token = resp.get("access_token", "")
        refresh_token = resp.get("refresh_token")
        save_credentials(access_token, api_url, refresh_token=refresh_token)
        print_success(f"Logged in as {email}{where}")
        _company_hint()
    elif not email:
        tokens = browser_login(api_url, open_browser=open_browser)
        save_credentials(tokens["access_token"], api_url, refresh_token=tokens.get("refresh_token"))
        data = api_get("/api/auth/me")
        print_success(f"Logged in as {data['email']} (in the browser){where}")
        _company_hint()
    else:
        if not password:
            password = typer.prompt("Password", hide_input=True)
        save_credentials("", api_url)
        resp = password_login(email, password, otp)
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
