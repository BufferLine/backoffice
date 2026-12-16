"""Browser login for the CLI (`acct login`): a link and a code, approved on the web.

1. POST /api/auth/device: the CLI gets a secret device code and a short user code.
2. The person opens /device in their browser, signs in there, sees which program asks (what it
   calls itself, from where, when), and approves or denies: GET and POST /api/auth/device/{code}.
3. The CLI polls POST /api/auth/device/token: 202 while pending, then a login, once.

The CLI never sees a password, so an AI agent can run `acct login` and only show the link.

Against phishing (someone else starts a login and sends you the link, RFC 8628 section 5.4): the
page shows where the request came from next to your own address, and says to approve only a
login you started. Only a login made with a password can approve (a program's login can't
approve another program); approvals are audited; a password change before the program collects
its login voids it.
"""
import hashlib
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from slowapi import Limiter
from slowapi.util import get_remote_address
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthenticatedUser, get_password_login
from app.config import settings
from app.database import get_db
from app.models.device_login import DeviceLogin
from app.models.user import User
from app.schemas.device_login import (
    DeviceLoginDecision,
    DeviceLoginPending,
    DeviceLoginPoll,
    DeviceLoginRequest,
    DeviceLoginStart,
    DeviceLoginStarted,
)
from app.schemas.user import LoginResponse
from app.services.audit import AuditService
from app.services.auth import AMR_DEVICE, AMR_PASSWORD, create_access_token, create_refresh_token
from app.services.company import list_memberships
from app.tenancy import set_company_context

router = APIRouter()
limiter = Limiter(key_func=get_remote_address)

EXPIRES_IN = 600  # seconds to approve
INTERVAL = 5  # seconds between polls
# Consonants only: no vowels (no words), no 0/O or 1/I to confuse. 20^8 codes.
_ALPHABET = "BCDFGHJKLMNPQRSTVWXZ"
# Controls, and characters that hide or reorder text (zero-width, bidi, line/paragraph separators).
_HIDDEN = re.compile(
    "[\u0000-\u001f\u007f-\u009f­؜᠎​-‏ -‮⁠-⁯﻿]"
)


def _hash(device_code: str) -> str:
    return hashlib.sha256(device_code.encode()).hexdigest()


def normalize_user_code(code: str) -> str:
    """'bcdf-ghjk', 'BCDF GHJK' -> 'BCDFGHJK'."""
    return re.sub(r"[^A-Z]", "", code.upper())


def format_user_code(code: str) -> str:
    return f"{code[:4]}-{code[4:]}"


def _client_ip(request: Request) -> Optional[str]:
    # uvicorn sets this from X-Forwarded-For when the proxy is trusted (--forwarded-allow-ips).
    return request.client.host if request.client else None


async def _pending(db: AsyncSession, user_code: str) -> DeviceLogin:
    login = (await db.execute(
        select(DeviceLogin).where(DeviceLogin.user_code == normalize_user_code(user_code)).with_for_update()
    )).scalar_one_or_none()
    if login is None or login.status != "pending" or login.expires_at <= datetime.now(timezone.utc):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No login is waiting for this code. It may have expired (10 minutes) or been used: "
                   "run acct login again.",
        )
    return login


@router.post("", response_model=DeviceLoginStarted)
@limiter.limit("10/minute")
async def start(request: Request, body: DeviceLoginStart, db: Annotated[AsyncSession, Depends(get_db)]):
    now = datetime.now(timezone.utc)
    # Forget logins that ended a day ago.
    await db.execute(delete(DeviceLogin).where(DeviceLogin.expires_at < now - timedelta(days=1)))
    device_code = secrets.token_urlsafe(32)
    while True:
        user_code = "".join(secrets.choice(_ALPHABET) for _ in range(8))
        taken = (await db.execute(select(DeviceLogin.id).where(DeviceLogin.user_code == user_code))).first()
        if not taken:
            break
    client_name = _HIDDEN.sub("", body.client_name).strip()[:100] or "acct"
    db.add(DeviceLogin(
        device_code_hash=_hash(device_code), user_code=user_code, client_name=client_name,
        status="pending", requester_ip=_client_ip(request), expires_at=now + timedelta(seconds=EXPIRES_IN),
    ))
    await db.flush()
    uri = f"{settings.web_base_url}/device"
    return DeviceLoginStarted(
        device_code=device_code,
        user_code=format_user_code(user_code),
        verification_uri=uri,
        verification_uri_complete=f"{uri}?code={format_user_code(user_code)}",
        expires_in=EXPIRES_IN,
        interval=INTERVAL,
    )


@router.post("/token", response_model=LoginResponse, responses={202: {"model": DeviceLoginPending}})
@limiter.limit("60/minute")
async def token(request: Request, body: DeviceLoginPoll, db: Annotated[AsyncSession, Depends(get_db)]):
    """202 while waiting; 200 with a login once approved (only once); 429 polled too often;
    403 denied; 410 expired or used."""
    now = datetime.now(timezone.utc)
    login = (await db.execute(
        select(DeviceLogin).where(DeviceLogin.device_code_hash == _hash(body.device_code)).with_for_update()
    )).scalar_one_or_none()
    if login is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unknown login: run acct login again")
    if login.status == "denied":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="The login was denied in the browser")
    if login.status == "used":
        raise HTTPException(status_code=status.HTTP_410_GONE, detail="This login was already used: run acct login again")
    if login.expires_at <= now:  # pending, or approved and never collected
        raise HTTPException(status_code=status.HTTP_410_GONE,
                            detail="The code expired before the login was collected: run acct login again")
    if login.status == "pending":
        # Per login, not per address: everyone behind one proxy shares an address.
        too_soon = login.last_polled_at and (now - login.last_polled_at).total_seconds() < INTERVAL - 1
        login.last_polled_at = now
        await db.commit()
        if too_soon:
            raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                                detail=f"slow_down: poll every {INTERVAL} seconds")
        return JSONResponse(status_code=status.HTTP_202_ACCEPTED, content=DeviceLoginPending().model_dump())

    # approved: issue once, and record that before answering.
    login.status = "used"
    user = (await db.execute(select(User).where(User.id == login.user_id))).scalar_one_or_none()
    await db.commit()
    if user is None or not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="User not found or inactive")
    if login.token_version != user.token_version:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="The password was changed after the approval: run acct login again")
    return LoginResponse(
        access_token=create_access_token(user.id, user.token_version, AMR_DEVICE),
        refresh_token=create_refresh_token(user.id, user.token_version, AMR_DEVICE),
    )


def _password_login_only(user: AuthenticatedUser) -> None:
    if user.amr != AMR_PASSWORD:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Approve in a browser where you signed in with your password: a program's login can't "
                   "approve another program",
        )


@router.get("/{user_code}", response_model=DeviceLoginRequest)
@limiter.limit("30/minute")
async def show(
    request: Request,
    user_code: str,
    current_user: Annotated[AuthenticatedUser, Depends(get_password_login)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """What asks to sign in, for the approval page. Needs a password login in the browser."""
    _password_login_only(current_user)
    login = await _pending(db, user_code)
    return DeviceLoginRequest(
        user_code=format_user_code(login.user_code), client_name=login.client_name,
        requester_ip=login.requester_ip, your_ip=_client_ip(request),
        created_at=login.created_at, expires_at=login.expires_at,
    )


@router.post("/{user_code}", status_code=status.HTTP_204_NO_CONTENT)
@limiter.limit("10/minute")
async def decide(
    request: Request,
    user_code: str,
    body: DeviceLoginDecision,
    current_user: Annotated[AuthenticatedUser, Depends(get_password_login)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> None:
    """Approve (the program signs in as you) or deny."""
    _password_login_only(current_user)
    login = await _pending(db, user_code)
    if body.approve:
        login.status = "approved"
        login.user_id = current_user.id
        login.token_version = current_user.user.token_version
    else:
        login.status = "denied"
    await db.flush()
    # The account is shared: each company the person works for keeps the record.
    for membership in await list_memberships(db, current_user.id, active_only=False):
        await set_company_context(db, membership.company.id)
        await AuditService(db).log(
            action="user.device_login_" + ("approve" if body.approve else "deny"),
            entity_type="user", entity_id=current_user.id, actor_id=current_user.id,
            input_data={"client_name": login.client_name, "requester_ip": login.requester_ip,
                        "approver_ip": _client_ip(request)},
        )
    await db.commit()  # before the page says "approved"
    return None
