"""Send feedback about the backoffice to its maintainers (BufferLine).

The CLI posts to the backend of the selected profile, which forwards it to
BufferLine's feedback inbox (see docs/feedback.md). Only what is passed here is
sent, after it is shown: never ledger data.
"""
import re
import sys
from typing import Optional

import typer

from acct import __version__, config
from acct.api_client import _handle_error, _request
from acct.formatters import print_error, print_success
from acct.version import cli_commit

app = typer.Typer(help="Send feedback about the backoffice to its maintainers")

CATEGORIES = ("bug", "idea", "question", "other")
MAX_TEXT = 4000
MAX_COMMAND = 500
MAX_ERROR = 4000
TRUNCATED = "...(truncated)\n"

# Characters that are invisible in the preview but readable by models (zero-width,
# bidi overrides, Unicode tag characters, variation selectors, controls). Removed
# before the preview so the person confirming sees everything that is sent.
HIDDEN_CHARS = re.compile(
    "[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f"
    "\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u3164\uffa0"
    "\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff\ufe00-\ufe0f"
    "\U000e0000-\U000e007f\U000e0100-\U000e01ef]"
)


def _strip_hidden(value: Optional[str]) -> tuple[Optional[str], int]:
    if value is None:
        return None, 0
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    cleaned, n = HIDDEN_CHARS.subn("", value)
    return cleaned, n


def cli_version() -> str:
    return __version__


def _tail(text: str, limit: int) -> str:
    """Keep the end of long error output: that is where the error usually is."""
    if len(text) <= limit:
        return text
    return TRUNCATED + text[-(limit - len(TRUNCATED)):]


def _destination() -> Optional[dict]:
    """Where this profile's server forwards feedback; None if it cannot say."""
    resp = _request("get", "/api/feedback/destination")
    if resp.status_code == 404:
        return None  # server predates the feedback relay
    _handle_error(resp)
    return resp.json()


def _describe(dest: Optional[dict]) -> str:
    if dest is None:
        return "unknown (this server has no feedback relay; upgrade it)"
    if not dest.get("configured"):
        return "nowhere: feedback is turned off on this server (FEEDBACK_UPSTREAM_URL), so nothing can be sent"
    return f"{dest['upstream_url']} (installation {dest['install_id']})"


@app.command()
def send(
    text: str = typer.Argument(..., help="The feedback, in your own words"),
    category: str = typer.Option("other", "--category", "-c", help="bug | idea | question | other"),
    command: Optional[str] = typer.Option(None, "--command", help="The acct command this is about, e.g. 'acct invoice issue ...'"),
    error: Optional[str] = typer.Option(None, "--error", help="Error output of that command"),
    error_file: Optional[str] = typer.Option(None, "--error-file", help="Read error output from a file ('-' for stdin)"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Send without the confirmation prompt"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show exactly what would be sent, and send nothing"),
) -> None:
    """Send feedback to the backoffice maintainers (shows it first; asks before sending)."""
    text, hidden = _strip_hidden(text)
    command, n = _strip_hidden(command)
    hidden += n
    if category not in CATEGORIES:
        print_error(f"--category must be one of: {', '.join(CATEGORIES)}")
        raise typer.Exit(2)
    if not text.strip():
        print_error("Feedback text is empty")
        raise typer.Exit(2)
    if len(text) > MAX_TEXT:
        print_error(f"Feedback text is {len(text)} characters; the limit is {MAX_TEXT}. Shorten it.")
        raise typer.Exit(2)
    if command is not None and len(command) > MAX_COMMAND:
        print_error(f"--command is longer than {MAX_COMMAND} characters")
        raise typer.Exit(2)
    if error is not None and error_file is not None:
        print_error("Use either --error or --error-file, not both")
        raise typer.Exit(2)
    if error_file is not None:
        try:
            error = sys.stdin.read() if error_file == "-" else open(error_file, encoding="utf-8", errors="replace").read()
        except OSError as e:
            print_error(f"Cannot read {error_file}: {e}")
            raise typer.Exit(2)
    if error is not None:
        error, n = _strip_hidden(error)
        hidden += n
        error = _tail(error, MAX_ERROR)

    payload = {"category": category, "text": text, "cli_version": cli_version()}
    commit = cli_commit()
    if commit:
        payload["cli_commit"] = commit[:12]
    if command:
        payload["command"] = command
    if error:
        payload["error_output"] = error

    dest = _destination()
    typer.echo("Feedback to send (nothing else is attached: no ledger, client or payroll data):")
    typer.echo(f"  profile:     {config.current_profile()} ({config.get_api_url()})")
    typer.echo(f"  delivered:   {_describe(dest)}")
    typer.echo(f"  category:    {category}")
    typer.echo(f"  cli_version: {payload['cli_version']}" + (f" ({payload['cli_commit']})" if commit else ""))
    typer.echo("  + added by the server: service 'backoffice', installation id, backend version and commit")
    if hidden:
        typer.echo(f"  ! removed {hidden} invisible character(s) (zero-width, bidi, tag, control) from the text")
    if command:
        typer.echo(f"  command:     {command}")
    typer.echo("  text:")
    for line in text.splitlines() or [""]:
        typer.echo(f"    {line}")
    if error:
        typer.echo("  error_output:")
        for line in error.splitlines():
            typer.echo(f"    {line}")

    if dry_run:
        typer.echo("\nDry run: nothing was sent.")
        return
    if dest is not None and not dest.get("configured"):
        print_error("Feedback is turned off on this server (FEEDBACK_UPSTREAM_URL is empty). Nothing was sent.")
        raise typer.Exit(1)
    if not yes and not typer.confirm("\nSend this feedback?", default=False):
        typer.echo("Not sent.")
        raise typer.Exit(1)

    resp = _request("post", "/api/feedback", json=payload)
    if resp.status_code == 429:
        retry = resp.headers.get("Retry-After")
        wait = f" Try again in {int(retry) // 60 + 1} minutes." if retry and retry.isdigit() else ""
        print_error(f"Feedback is rate limited.{wait} Nothing was delivered.")
        raise typer.Exit(1)
    _handle_error(resp)
    data = resp.json()
    note = " (already received)" if data.get("status") == "duplicate" else ""
    print_success(f"Feedback sent{note}: {data['id']}")


@app.command()
def status() -> None:
    """Show where feedback from this profile's server is delivered."""
    typer.echo(f"profile:   {config.current_profile()} ({config.get_api_url()})")
    typer.echo(f"delivered: {_describe(_destination())}")
