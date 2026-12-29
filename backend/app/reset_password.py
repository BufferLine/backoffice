"""Set a new password for an account, on the server itself: for a group administrator who
forgot their own and has no other group administrator to reset it.

    cd backend && .venv/bin/python -m app.reset_password you@example.com --env-file ../.env.production

Whoever can run this can already read and write the database, so it asks for no login. It does
what a reset by a group administrator does: signs the account out everywhere, revokes its API
tokens, and records it in the audit log of each of its companies. Two-factor authentication
stays on unless --turn-off-2fa is given.
"""
import argparse
import asyncio
import getpass
import logging
import sys
from contextlib import asynccontextmanager


class ResetError(Exception):
    """Nothing was changed; the message says why."""


def database_url_from(path: str) -> str:
    """DATABASE_URL from a KEY=value file, read as text: nothing in the file is run."""
    from dotenv import dotenv_values

    try:
        with open(path, encoding="utf-8") as f:
            value = dotenv_values(stream=f, interpolate=False).get("DATABASE_URL")
    except OSError as e:
        raise ResetError(f"Cannot read {path}: {e.strerror}") from e
    if not value:
        raise ResetError(f"{path} has no DATABASE_URL")
    return value


async def reset(db, email: str, password: str, turn_off_2fa: bool = False) -> list[str]:
    """Set the password and end every session. Returns the codes of the companies whose audit
    log records it. The caller commits."""
    from sqlalchemy import select

    from app.models.user import User
    from app.services import two_factor
    from app.services.audit import AuditService
    from app.services.auth import end_sessions, hash_password
    from app.services.company import find_user_by_email, list_memberships
    from app.tenancy import set_company_context

    found = await find_user_by_email(db, email)
    if found is None:
        raise ResetError(f"No account has the email {email}")
    user = (await db.execute(select(User).where(User.id == found.id).with_for_update()
                             .execution_options(populate_existing=True))).scalar_one()
    if not user.is_active:
        raise ResetError(f"{user.email}'s account is deactivated; a group administrator can bring it back "
                         "(acct company add-member CODE --email ... --reset-password)")
    user.password_hash = hash_password(password)
    had_2fa = two_factor.enabled(user)
    if turn_off_2fa:
        two_factor.turn_off(user)
    await end_sessions(db, user)
    await db.flush()
    codes = []
    for membership in await list_memberships(db, user.id, active_only=False):
        codes.append(membership.company.code)
        await set_company_context(db, membership.company.id)
        await AuditService(db).log(
            action="user.password_reset", entity_type="user", entity_id=user.id, actor_type="system",
            input_data={"email": user.email, "on_server": True, "two_factor_turned_off": turn_off_2fa and had_2fa},
        )
    return codes


@asynccontextmanager
async def _session(url: str):
    """A session of its own. No statement cache: the URL may be a transaction pooler's."""
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

    import app.models  # noqa: F401  (every model, so relationships resolve)

    engine = create_async_engine(url, connect_args={"statement_cache_size": 0})
    try:
        async with AsyncSession(engine, expire_on_commit=False, autoflush=False) as db:
            yield db
    finally:
        await engine.dispose()


async def _describe(url: str, email: str) -> bool:
    """Show whose account this is, before asking for a password. Returns whether 2FA is on."""
    from app.services import two_factor
    from app.services.company import find_user_by_email

    async with _session(url) as db:
        user = await find_user_by_email(db, email)
        if user is None:
            raise ResetError(f"No account has the email {email}")
        has_2fa = two_factor.enabled(user)
        print(f"Account:  {user.name} <{user.email}>{'' if user.is_active else ' (deactivated)'}")
        print(f"2FA:      {'on' if has_2fa else 'off'}")
        return has_2fa


async def _save(url: str, email: str, password: str, turn_off_2fa: bool) -> list[str]:
    async with _session(url) as db:
        codes = await reset(db, email, password, turn_off_2fa)
        await db.commit()
        return codes


def _ask_password() -> str:
    from app.schemas.user import _validate_password

    password = getpass.getpass("New password (8 characters or more): ")
    if password != getpass.getpass("New password again: "):
        raise ResetError("The passwords differ")
    try:
        password = _validate_password(password)
    except ValueError as e:
        raise ResetError(str(e)) from e
    if len(password.encode()) > 72:  # bcrypt's limit
        raise ResetError("The password is too long (72 bytes at most)")
    return password


def main(argv: list[str] | None = None) -> int:
    from sqlalchemy.engine import make_url

    from app.config import settings

    parser = argparse.ArgumentParser(prog="python -m app.reset_password",
                                     description="Set a new password for an account, on the server itself.")
    parser.add_argument("email")
    parser.add_argument("--env-file", help="read DATABASE_URL from this file (default: the server's settings)")
    parser.add_argument("--turn-off-2fa", action="store_true",
                        help="also turn off two-factor authentication (lost phone and recovery codes)")
    args = parser.parse_args(argv)
    saving = False
    try:
        url = database_url_from(args.env_file) if args.env_file else settings.DATABASE_URL
        shown = make_url(url)
        print(f"Database: {shown.database} on {shown.host}:{shown.port or 5432}")
        has_2fa = asyncio.run(_describe(url, args.email))
        # Asked outside the event loop, so that Ctrl-C stops at once.
        password = _ask_password()
        print("This signs the account out everywhere and revokes its API tokens"
              + (", and turns off two-factor authentication." if args.turn_off_2fa and has_2fa else "."))
        if input("Type yes to go on: ").strip().lower() != "yes":
            raise ResetError("Stopped")
        saving = True
        codes = asyncio.run(_save(url, args.email, password, args.turn_off_2fa))
    except ResetError as e:
        print(f"{e}. Nothing was changed.", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("\nStopped while saving: the password may have changed. Try the new one, or run this again."
              if saving else "\nStopped. Nothing was changed.", file=sys.stderr)
        return 1
    print("Password reset. Recorded in the audit log of: " + (", ".join(codes) or "no company (it belongs to none)"))
    if has_2fa and not args.turn_off_2fa:
        print("Two-factor authentication is still on: signing in also asks for a code.")
    return 0


if __name__ == "__main__":
    logging.disable(logging.WARNING)  # the settings' warnings are about running the server
    sys.exit(main())
