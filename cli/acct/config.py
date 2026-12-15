import json
import os
import sys
import re
from pathlib import Path
from typing import Optional

# ACCT_CONFIG_DIR lets scripts (e.g. scripts/e2e-cli.sh) use throwaway credentials
# without overwriting the operator's own ~/.acct login.
CONFIG_DIR = Path(os.environ.get("ACCT_CONFIG_DIR") or Path.home() / ".acct")
# The default profile keeps the original location, so existing logins keep working.
CREDENTIALS_FILE = CONFIG_DIR / "credentials.json"
DEFAULT_API_URL = "http://localhost:8000"
DEFAULT_PROFILE = "default"

_PROFILE_NAME = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_COMPANY_CODE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
_active_profile: Optional[str] = None
_active_company: Optional[str] = None
_warned_saved_company = False


class ProfileError(ValueError):
    pass


def _validate(name: str) -> str:
    if not _PROFILE_NAME.match(name):
        raise ProfileError(f"Invalid profile name {name!r}: use 1-32 letters, digits, '-' or '_'")
    return name


def set_profile(name: Optional[str]) -> None:
    """Select the profile for this process (from `acct --profile`). None falls back to ACCT_PROFILE."""
    global _active_profile
    _active_profile = _validate(name) if name else None


def set_company(code: Optional[str]) -> None:
    """Select the company for this process (from `acct --company`). None falls back to
    ACCT_COMPANY, then to the profile's default (`acct company use`)."""
    global _active_company
    _active_company = _validate_company(code) if code else None


def _validate_company(code: str) -> str:
    code = code.strip().lower()
    if not _COMPANY_CODE.match(code):
        raise ProfileError(f"Invalid company code {code!r}: use 1-32 lowercase letters, digits or '-'")
    return code


def current_company() -> Optional[str]:
    """The company requests act for, or None to let the server pick your only company."""
    return company_choice()[0]


def company_choice() -> tuple[Optional[str], Optional[str]]:
    """(company code, where the choice came from), or (None, None) when nothing is chosen."""
    saved_source = f"profile '{current_profile()}' default (acct company use)"
    for name, source in (
        (_active_company, "--company"),
        (os.environ.get("ACCT_COMPANY"), "ACCT_COMPANY"),
        (_load_credentials().get("company"), saved_source),
    ):
        if not name:
            continue
        try:
            return _validate_company(name), source
        except ProfileError as e:
            if source != saved_source:
                raise ProfileError(f"{e} (from {source})") from None
            # A broken saved default must not block every command, including the one that
            # clears it: ignore it, and say how to fix it.
            global _warned_saved_company
            if not _warned_saved_company:
                _warned_saved_company = True
                print(f"Warning: ignoring {source}: {e}. Clear it with: acct company use --clear",
                      file=sys.stderr)
    return None, None


def saved_default_company() -> Optional[str]:
    """This profile's 'acct company use' choice, whatever --company or ACCT_COMPANY say."""
    return _load_credentials().get("company")


def save_default_company(code: Optional[str]) -> None:
    """Remember (or with None, forget) the company this profile acts for."""
    creds = _load_credentials()
    if code:
        creds["company"] = _validate_company(code)
    else:
        creds.pop("company", None)
    _write(creds)


def current_profile() -> str:
    name = _active_profile or os.environ.get("ACCT_PROFILE") or DEFAULT_PROFILE
    return _validate(name)


def credentials_file(profile: Optional[str] = None) -> Path:
    name = _validate(profile) if profile else current_profile()
    if name == DEFAULT_PROFILE:
        return CREDENTIALS_FILE
    return CONFIG_DIR / "profiles" / f"{name}.json"


def list_profiles() -> list[dict]:
    """Every saved profile with its server, default first."""
    found = []
    if CREDENTIALS_FILE.exists():
        found.append((DEFAULT_PROFILE, CREDENTIALS_FILE))
    profiles_dir = CONFIG_DIR / "profiles"
    if profiles_dir.is_dir():
        found += sorted((p.stem, p) for p in profiles_dir.glob("*.json") if _PROFILE_NAME.match(p.stem))
    out = []
    for name, path in found:
        try:
            creds = json.loads(path.read_text())
        except (OSError, ValueError):
            creds = {}
        out.append({
            "profile": name,
            "api_url": creds.get("api_url", DEFAULT_API_URL),
            "logged_in": bool(creds.get("token")),
        })
    return out


def check_login_target(api_url: str, replace: bool = False) -> None:
    """Refuse to point a profile that is logged in to one server at a different server.

    Logging in to localhost used to overwrite a production login silently. A different
    server belongs in its own profile (`acct --profile local login ...`), unless the
    caller explicitly asks to replace this profile's server.
    """
    creds = _load_credentials()
    saved = creds.get("api_url")
    if replace or not creds.get("token") or not saved or saved.rstrip("/") == api_url.rstrip("/"):
        return
    profile = current_profile()
    raise ProfileError(
        f"Profile '{profile}' is logged in to {saved}. To log in to {api_url}, use another profile "
        f"(e.g. acct --profile local login --api-url {api_url}) or pass --replace to switch '{profile}'."
    )


def get_api_url() -> str:
    creds = _load_credentials()
    return creds.get("api_url", DEFAULT_API_URL)


def get_token() -> Optional[str]:
    creds = _load_credentials()
    return creds.get("token")


def get_refresh_token() -> Optional[str]:
    creds = _load_credentials()
    return creds.get("refresh_token")


def save_credentials(token: str, api_url: str = DEFAULT_API_URL, refresh_token: Optional[str] = None) -> None:
    old = _load_credentials()
    data = {"token": token, "api_url": api_url}
    if refresh_token:
        data["refresh_token"] = refresh_token
    # A chosen company stays chosen across logins to the same server.
    if old.get("company") and (old.get("api_url") or "").rstrip("/") == api_url.rstrip("/"):
        data["company"] = old["company"]
    _write(data)


def _write(data: dict) -> None:
    path = credentials_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2))
    path.chmod(0o600)


def update_token(token: str) -> None:
    """Update only the access token, preserving other credentials."""
    creds = _load_credentials()
    creds["token"] = token
    _write(creds)


def clear_credentials() -> None:
    path = credentials_file()
    if path.exists():
        path.unlink()


def _load_credentials() -> dict:
    path = credentials_file()
    if path.exists():
        return json.loads(path.read_text())
    return {}
