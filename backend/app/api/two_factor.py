"""Turn two-factor authentication on or off for yourself (an authenticator app's codes).

1. POST /api/auth/2fa/setup: a new secret, as a QR code to scan and as text, and a setup token.
2. POST /api/auth/2fa/enable with the setup token and the first code from the app: it is on,
   and the answer has ten recovery codes (shown once).
From then on, logging in with a password also needs a code (POST /api/auth/login, "otp").

Only a password login (not an API token or a program's browser login) changes this: a program
must not turn on 2FA with a secret only it knows, or turn it off.
"""
from datetime import datetime, timedelta, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from jose import JWTError, jwt
from slowapi import Limiter
from slowapi.util import get_remote_address
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthenticatedUser, get_password_login
from app.config import settings
from app.database import get_db
from app.schemas.two_factor import RecoveryCodes, TwoFactorConfirm, TwoFactorEnable, TwoFactorSetup
from app.services import two_factor
from app.services.audit import AuditService
from app.services.auth import ALGORITHM, AMR_PASSWORD, verify_password
from app.services.company import list_memberships
from app.tenancy import set_company_context

router = APIRouter()
limiter = Limiter(key_func=get_remote_address)


def _password_login(user: AuthenticatedUser) -> None:
    if user.amr != AMR_PASSWORD:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Two-factor settings need a login with your password (web Settings, or acct login --email)",
        )


async def audit_account(db: AsyncSession, user_id, action: str, actor_id=None, input_data: dict | None = None) -> None:
    """Record something about a person's account in every company they work for (the account
    is shared). Leaves no company chosen: callers outside a company request only."""
    for membership in await list_memberships(db, user_id, active_only=False):
        await set_company_context(db, membership.company.id)
        await AuditService(db).log(action=action, entity_type="user", entity_id=user_id,
                                   actor_id=actor_id or user_id, input_data=input_data or {})


async def _audit(db: AsyncSession, user: AuthenticatedUser, action: str) -> None:
    await audit_account(db, user.id, action)


def refuse_locked(user) -> None:
    if two_factor.locked(user):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                            detail="Too many wrong two-factor codes: try again in 15 minutes")


async def check_code(db: AsyncSession, user, code: str, wrong: HTTPException) -> str:
    """two_factor.check with the row locked (one code, one use, even for two requests at once).
    A wrong code is committed (it counts towards the lock) before `wrong` is raised."""
    await db.refresh(user, with_for_update=True)
    refuse_locked(user)
    used = two_factor.check(user, code)
    if used is None:
        if two_factor.locked(user):
            await audit_account(db, user.id, "user.2fa_locked")
        await db.commit()
        raise wrong
    if used == "recovery":
        await audit_account(db, user.id, "user.2fa_recovery_code_used",
                            input_data={"left": len(user.totp_recovery_hashes or [])})
    return used


async def _confirm(db: AsyncSession, user: AuthenticatedUser, body: TwoFactorConfirm) -> None:
    if not two_factor.enabled(user.user):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Two-factor authentication is not on")
    if not verify_password(body.password, user.user.password_hash):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Wrong password")
    await check_code(db, user.user, body.code, HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST, detail="Wrong or already used two-factor code"))


@router.post("/setup", response_model=TwoFactorSetup)
async def setup(current_user: Annotated[AuthenticatedUser, Depends(get_password_login)]):
    _password_login(current_user)
    if two_factor.enabled(current_user.user):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail="Two-factor authentication is already on; turn it off first to change the app")
    secret = two_factor.new_secret()
    uri = two_factor.otpauth_uri(secret, current_user.email)
    token = jwt.encode(
        {"sub": str(current_user.id), "type": "totp_setup", "secret": secret,
         "tv": current_user.user.token_version,
         "exp": datetime.now(timezone.utc) + timedelta(minutes=10)},
        settings.JWT_SECRET, algorithm=ALGORITHM,
    )
    return TwoFactorSetup(secret=secret, otpauth_uri=uri, qr_svg=two_factor.qr_svg(uri), setup_token=token)


@router.post("/enable", response_model=RecoveryCodes)
@limiter.limit("10/minute")
async def enable(
    request: Request,
    body: TwoFactorEnable,
    current_user: Annotated[AuthenticatedUser, Depends(get_password_login)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    _password_login(current_user)
    # Your password too: a stolen session must not lock you out with an app only it has.
    if not verify_password(body.password, current_user.user.password_hash):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Wrong password")
    await db.refresh(current_user.user, with_for_update=True)  # one enable at a time
    if two_factor.enabled(current_user.user):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Two-factor authentication is already on")
    try:
        payload = jwt.decode(body.setup_token, settings.JWT_SECRET, algorithms=[ALGORITHM])
    except JWTError:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="The setup expired (10 minutes): start again")
    if (payload.get("type") != "totp_setup" or payload.get("sub") != str(current_user.id)
            or payload.get("tv") != current_user.user.token_version):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Not your setup: start again")
    secret = payload["secret"]
    step = two_factor.matching_step(secret, body.code)
    if step is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="Wrong code: check the app shows Backoffice and your email, and the phone's clock")
    codes = two_factor.turn_on(current_user.user, secret, step)
    await db.flush()
    await _audit(db, current_user, "user.2fa_enable")
    await db.commit()  # before showing the recovery codes
    return RecoveryCodes(recovery_codes=codes)


@router.post("/disable", status_code=status.HTTP_204_NO_CONTENT)
@limiter.limit("5/minute")
async def disable(
    request: Request,
    body: TwoFactorConfirm,
    current_user: Annotated[AuthenticatedUser, Depends(get_password_login)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> None:
    _password_login(current_user)
    await _confirm(db, current_user, body)
    two_factor.turn_off(current_user.user)
    await db.flush()
    await _audit(db, current_user, "user.2fa_disable")
    await db.commit()
    return None


@router.post("/recovery-codes", response_model=RecoveryCodes)
@limiter.limit("5/minute")
async def new_recovery_codes(
    request: Request,
    body: TwoFactorConfirm,
    current_user: Annotated[AuthenticatedUser, Depends(get_password_login)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Replace your recovery codes (the old ones stop working)."""
    _password_login(current_user)
    await _confirm(db, current_user, body)
    codes, hashes = two_factor.new_recovery_codes()
    current_user.user.totp_recovery_hashes = hashes
    await db.flush()
    await _audit(db, current_user, "user.2fa_recovery_codes")
    await db.commit()
    return RecoveryCodes(recovery_codes=codes)
