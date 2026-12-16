import uuid
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from jose import JWTError
from slowapi import Limiter
from slowapi.util import get_remote_address
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthenticatedUser, get_identity, get_optional_company_user, get_password_login
from app.models.company import Company
from app.models.user import api_token_companies
from app.database import get_db
from app.models.user import ApiToken, User
from app.schemas.user import (
    ApiTokenCreate,
    ApiTokenCreated,
    ApiTokenResponse,
    LoginRequest,
    CompanyBrief,
    LoginResponse,
    MeResponse,
    MembershipBrief,
    RefreshRequest,
    RoleResponse,
)
from app.services.auth import (
    AMR_PASSWORD,
    authenticate_user,
    create_access_token,
    create_api_token,
    create_refresh_token,
    end_sessions,
    hash_password,
    token_is_current,
    verify_password,
    verify_token,
)
from app.api.two_factor import check_code
from app.services import two_factor
from app.services.audit import AuditService
from app.tenancy import set_company_context
from app.schemas.user import PasswordChange
from app.services.company import company_matches, list_memberships

router = APIRouter()
limiter = Limiter(key_func=get_remote_address)
# Clients ask for the code when they see this (the detail says it in words).
TWO_FACTOR_REQUIRED = {"X-Two-Factor": "required"}


@router.post("/login", response_model=LoginResponse)
@limiter.limit("5/minute")
async def login(
    request: Request,
    body: LoginRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> LoginResponse:
    user = await authenticate_user(db, body.email, body.password)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )
    if two_factor.enabled(user):
        # The password was right; now the authenticator app's code (or a recovery code).
        if not body.otp:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, headers=TWO_FACTOR_REQUIRED,
                                detail="Two-factor code required: enter the code from your authenticator app")
        await check_code(db, user, body.otp, HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, headers=TWO_FACTOR_REQUIRED,
            detail="Wrong or already used two-factor code"))
        await db.commit()  # the code (or recovery code) is used up

    access_token = create_access_token(user.id, user.token_version)
    refresh_token = create_refresh_token(user.id, user.token_version)

    return LoginResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        token_type="bearer",
    )


@router.post("/refresh", response_model=LoginResponse)
@limiter.limit("10/minute")
async def refresh(
    request: Request,
    body: RefreshRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> LoginResponse:
    refresh_token = body.refresh_token

    try:
        payload = verify_token(refresh_token)
    except JWTError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired refresh token",
        )

    if payload.get("type") != "refresh":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token type",
        )

    try:
        user_id = uuid.UUID(payload["sub"])
    except (KeyError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token subject",
        )

    user_result = await db.execute(select(User).where(User.id == user_id))
    user = user_result.scalar_one_or_none()
    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or inactive",
        )
    if not token_is_current(payload, user):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session ended (password changed or reset); log in again",
        )

    amr = payload.get("amr", AMR_PASSWORD)  # tokens from before amr: password logins
    new_access_token = create_access_token(user_id, user.token_version, amr)
    new_refresh_token = create_refresh_token(user_id, user.token_version, amr)

    return LoginResponse(
        access_token=new_access_token,
        refresh_token=new_refresh_token,
        token_type="bearer",
    )


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    current_user: Annotated[AuthenticatedUser, Depends(get_identity)],
) -> None:
    # JWT tokens are stateless; no server-side revocation for JWT-based sessions.
    # API token revocation is handled via DELETE /api/auth/api-tokens/{id}.
    return None


@router.get("/api-tokens", response_model=list[ApiTokenResponse])
async def list_tokens(
    current_user: Annotated[AuthenticatedUser, Depends(get_password_login)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> list[ApiTokenResponse]:
    """List all API tokens for the current user (excluding revoked), with their company filter."""
    tokens = (await db.execute(
        select(ApiToken)
        .where(ApiToken.user_id == current_user.id, ApiToken.revoked_at.is_(None))
        .order_by(ApiToken.created_at.desc())
    )).scalars().all()
    codes: dict[uuid.UUID, list[str]] = {}
    for token_id, code in await db.execute(
        select(api_token_companies.c.token_id, Company.code)
        .join(Company, Company.id == api_token_companies.c.company_id)
        .where(api_token_companies.c.token_id.in_([t.id for t in tokens]))
        .order_by(Company.code)
    ):
        codes.setdefault(token_id, []).append(code)
    return [
        ApiTokenResponse(
            id=t.id, name=t.name, companies=codes.get(t.id, []), last_used_at=t.last_used_at,
            expires_at=t.expires_at, created_at=t.created_at,
        )
        for t in tokens
    ]


@router.post("/api-tokens", response_model=ApiTokenCreated, status_code=status.HTTP_201_CREATED)
async def create_token(
    body: ApiTokenCreate,
    current_user: Annotated[AuthenticatedUser, Depends(get_password_login)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ApiTokenCreated:
    """Create a token whose company filter is ``companies`` (default: your only company).

    The token then reaches a company only while it is in the filter and you still belong
    to it. Needs a password login: tokens do not manage tokens.
    """
    mine = [m.company for m in await list_memberships(db, current_user.id)]
    if body.companies:
        chosen = []
        for requested in body.companies:
            match = next((c for c in mine if company_matches(c, requested)), None)
            if match is None:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"No access to company '{requested}'")
            chosen.append(match)
    elif len(mine) == 1:
        chosen = mine
    elif not mine:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You are not a member of any company")
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Name the companies this token may act for (companies; CLI: --company CODE, repeatable). "
                   f"One or more of: {', '.join(c.code for c in mine)}",
        )
    chosen = list({c.id: c for c in chosen}.values())

    raw_token, api_token = await create_api_token(
        db=db,
        user_id=current_user.id,
        name=body.name,
        company_ids=[c.id for c in chosen],
        expires_at=body.expires_at,
    )
    return ApiTokenCreated(
        id=api_token.id,
        name=api_token.name,
        companies=sorted(c.code for c in chosen),
        token=raw_token,
        created_at=api_token.created_at,
    )


@router.delete("/api-tokens/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_token(
    token_id: uuid.UUID,
    current_user: Annotated[AuthenticatedUser, Depends(get_password_login)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> None:
    result = await db.execute(
        select(ApiToken).where(
            ApiToken.id == token_id,
            ApiToken.user_id == current_user.id,
        )
    )
    api_token = result.scalar_one_or_none()
    if api_token is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="API token not found",
        )

    if api_token.revoked_at is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="API token already revoked",
        )

    api_token.revoked_at = datetime.now(timezone.utc)
    return None


@router.get("/me", response_model=MeResponse)
async def me(
    current_user: Annotated[AuthenticatedUser, Depends(get_optional_company_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> MeResponse:
    """Who you are, the companies you belong to, and your roles and permissions in the
    company this request acts for (none when you belong to several and named none)."""
    memberships = await list_memberships(db, current_user.id)
    if current_user.token_companies is not None:
        # An API token belongs to the companies in its filter only.
        memberships = [m for m in memberships if m.company.id in current_user.token_companies]
    return MeResponse(
        id=current_user.id,
        email=current_user.email,
        name=current_user.name,
        is_active=current_user.is_active,
        roles=[
            RoleResponse(
                id=r.id,
                name=r.name,
                description=r.description,
                is_system=r.is_system,
            )
            for r in current_user.roles
        ],
        two_factor_enabled=two_factor.enabled(current_user.user),
        permissions=current_user.permissions,
        is_group_admin=current_user.is_group_admin,
        company=CompanyBrief.model_validate(current_user.company) if current_user.company else None,
        companies=[
            MembershipBrief(
                id=m.company.id,
                code=m.company.code,
                name=m.company.name,
                roles=[r.name for r in m.roles],
            )
            for m in memberships
        ],
        created_at=current_user.created_at,
        updated_at=current_user.updated_at,
    )


@router.post("/password", response_model=LoginResponse)
@limiter.limit("5/minute")
async def change_password(
    request: Request,
    body: PasswordChange,
    identity: Annotated[AuthenticatedUser, Depends(get_password_login)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> LoginResponse:
    """Change your own password. Every other session and API token of yours stops working
    (an account someone else created, with a password they chose, becomes yours alone)."""
    user = identity.user
    if not verify_password(body.current_password, user.password_hash):
        # Not 401: the session is fine, and clients refresh and retry on a 401.
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Current password is wrong")
    user.password_hash = hash_password(body.new_password)
    await end_sessions(db, user)
    await db.flush()
    # The account is shared: each company the person works for keeps the record.
    for membership in await list_memberships(db, user.id, active_only=False):
        await set_company_context(db, membership.company.id)
        await AuditService(db).log(
            action="user.password_change", entity_type="user", entity_id=user.id, actor_id=user.id,
            input_data={},
        )
    # The new session signed in the way this one did: a program's (device) login stays one,
    # so a password change can't turn it into a password login that skipped the second factor.
    amr = identity.amr or AMR_PASSWORD
    return LoginResponse(
        access_token=create_access_token(user.id, user.token_version, amr),
        refresh_token=create_refresh_token(user.id, user.token_version, amr),
        token_type="bearer",
    )
