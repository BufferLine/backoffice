import uuid
from typing import Annotated

from fastapi import Depends, Header, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models.company import Company
from app.models.user import Role, User
from app.services.auth import api_token_company_ids, token_is_current, verify_api_token, verify_token
from app.services.company import (
    CompanyAccessError,
    CompanySelectionRequired,
    get_company,
    resolve_membership,
)
from app.tenancy import set_company_context

bearer_scheme = HTTPBearer(auto_error=False)

CompanyHeader = Annotated[
    str | None,
    Header(
        alias="X-Company",
        description="Company code (or id) to act for. Optional when you belong to one company.",
    ),
]


class AuthenticatedUser:
    """The ORM User, plus the company this request acts for and the user's roles there.

    ``company`` is None for identity-only endpoints (login tokens, the company list),
    and then ``permissions`` is empty: every permission is held in one company.
    """

    def __init__(
        self,
        user: User,
        permissions: list[str],
        roles: list[Role] | None = None,
        company: Company | None = None,
        token_companies: frozenset[uuid.UUID] | None = None,
        amr: str | None = None,
    ) -> None:
        self.user = user
        # How a login (JWT) was made: "pwd" or "device" (approved for a program). None: API token.
        self.amr = amr
        self.permissions = permissions
        self.roles = roles or []
        self.company = company
        self.company_id = company.id if company else None
        # Set when the caller used an API token: its company filter.
        self.token_companies = token_companies
        # Proxy common attributes so callers can treat this as a User-like object.
        self.id = user.id
        self.email = user.email
        self.name = user.name
        self.is_active = user.is_active
        # Group administration needs a password login: an API token is for company work,
        # so a group admin's token carries none of that authority (users, companies, tokens).
        self.is_group_admin = user.is_group_admin and token_companies is None
        self.created_at = user.created_at
        self.updated_at = user.updated_at


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_identity(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> AuthenticatedUser:
    """Who is calling. Acts for no company; use get_current_user for company data."""
    if credentials is None:
        raise _unauthorized("Not authenticated")

    token = credentials.credentials
    token_companies = None
    # Distinguish JWT (three dot-separated segments) from opaque API tokens.
    payload: dict | None = None
    if token.count(".") == 2:
        try:
            payload = verify_token(token)
            if payload.get("type") != "access":
                raise _unauthorized("Invalid token type")
            user_id = uuid.UUID(payload["sub"])
        except (JWTError, KeyError, ValueError):
            raise _unauthorized("Could not validate credentials")
    else:
        api_token = await verify_api_token(db, token)
        if api_token is None:
            raise _unauthorized("Invalid or revoked API token")
        user_id = api_token.user_id
        token_companies = await api_token_company_ids(db, api_token.id)

    user = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if user is None or not user.is_active:
        raise _unauthorized("User not found or inactive")
    if payload is not None and not token_is_current(payload, user):
        raise _unauthorized("Session ended (password changed or reset); log in again")
    amr = payload.get("amr", "pwd") if payload is not None else None
    return AuthenticatedUser(user=user, permissions=[], token_companies=token_companies, amr=amr)


async def _with_company(
    db: AsyncSession, identity: AuthenticatedUser, requested: str | None
) -> AuthenticatedUser:
    try:
        # An API token reaches only the companies in its filter that its user still belongs to.
        membership = await resolve_membership(db, identity.id, requested, identity.token_companies)
    except CompanyAccessError as e:
        detail = str(e)
        if (identity.is_group_admin and requested and detail.startswith("No access to company")
                and await get_company(db, requested) is not None):
            detail += (" (as a group administrator, you can add yourself: "
                       f"acct company add-member {requested} --email {identity.email} --role superadmin)")
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)
    except CompanySelectionRequired as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    await set_company_context(db, membership.company.id)
    permissions = sorted({f"{p.domain}:{p.action}" for r in membership.roles for p in r.permissions})
    return AuthenticatedUser(
        user=identity.user,
        permissions=permissions,
        roles=membership.roles,
        company=membership.company,
        token_companies=identity.token_companies,
        amr=identity.amr,
    )


async def get_current_user(
    identity: Annotated[AuthenticatedUser, Depends(get_identity)],
    db: Annotated[AsyncSession, Depends(get_db)],
    x_company: CompanyHeader = None,
) -> AuthenticatedUser:
    """The caller acting for one company: the one named in X-Company, or their only one.

    From here on the request's database session sees that company's rows only.
    """
    return await _with_company(db, identity, x_company)


async def get_optional_company_user(
    identity: Annotated[AuthenticatedUser, Depends(get_identity)],
    db: Annotated[AsyncSession, Depends(get_db)],
    x_company: CompanyHeader = None,
) -> AuthenticatedUser:
    """Like get_current_user, but acts for no company when none can be chosen."""
    try:
        return await _with_company(db, identity, x_company)
    except HTTPException:
        return identity


def require_permission(*perms: str):
    """Dependency factory: checks that the current user has ALL listed permissions
    in the company the request acts for.

    Use with Annotated:  Annotated[AuthenticatedUser, Depends(require_permission("x:y"))]
    Or as default:       user = Depends(require_permission("x:y"))
    """

    async def checker(
        current_user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    ) -> AuthenticatedUser:
        user_perms = set(current_user.permissions)
        missing = [p for p in perms if p not in user_perms]
        if missing:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient permissions",
            )
        return current_user

    return checker


def require_group_admin():
    async def checker(
        identity: Annotated[AuthenticatedUser, Depends(get_identity)],
    ) -> AuthenticatedUser:
        if identity.token_companies is not None:
            raise _password_login_required("manage companies")
        if not identity.is_group_admin:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Group administrators only")
        return identity

    return checker


def _password_login_required(what: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=f"API tokens are for company work; log in with your password to {what}",
    )


async def get_password_login(
    identity: Annotated[AuthenticatedUser, Depends(get_identity)],
) -> AuthenticatedUser:
    """The caller, logged in with a password (JWT), not an API token. For managing
    API tokens and the password: a token must not mint, list or revoke tokens, nor
    change the password (a leaked token could otherwise outlive its own revocation)."""
    if identity.token_companies is not None:
        raise _password_login_required("manage API tokens or your password")
    return identity
