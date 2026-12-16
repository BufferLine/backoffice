"""The companies (legal entities) of the group.

Listing shows the companies you belong to. Group administrators also see the others and
create companies at runtime; a new company is ready to use at once (settings, compliance
tasks, and its creator as superadmin).
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthenticatedUser, get_current_user, get_identity, require_group_admin
from app.database import get_db
from app.models.company import Company
from app.models.user import Role, User
from app.schemas.company_group import CompanyCreate, CompanyResponse, CompanyUpdate, MemberAdd
from app.services.audit import AuditService
from app.services.auth import end_sessions, hash_password
from app.services.company import (
    CompanyConflict,
    UnknownCurrency,
    create_company,
    get_company,
    grant_role,
    list_companies,
    list_memberships,
    member_company_ids,
    find_user_by_email,
)
from app.tenancy import set_company_context

router = APIRouter()


def _response(company: Company, roles: list[str]) -> CompanyResponse:
    return CompanyResponse(
        id=company.id, code=company.code, name=company.name, is_active=company.is_active,
        created_at=company.created_at, roles=roles,
    )


@router.get("", response_model=list[CompanyResponse])
async def list_my_companies(
    identity: Annotated[AuthenticatedUser, Depends(get_identity)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> list[CompanyResponse]:
    roles = {m.company.id: [r.name for r in m.roles] for m in await list_memberships(db, identity.id, active_only=False)}
    companies = await list_companies(db)
    if identity.token_companies is not None:
        # An API token sees the companies in its filter that are still yours.
        return [_response(c, roles[c.id]) for c in companies if c.id in identity.token_companies and c.id in roles]
    return [
        _response(c, roles.get(c.id, []))
        for c in companies
        if c.id in roles or identity.is_group_admin
    ]


@router.get("/current", response_model=CompanyResponse)
async def current_company(
    current_user: Annotated[AuthenticatedUser, Depends(get_current_user)],
) -> CompanyResponse:
    """The company a request acts for: the X-Company header, or your only company."""
    return _response(current_user.company, [r.name for r in current_user.roles])


@router.post("", response_model=CompanyResponse, status_code=status.HTTP_201_CREATED)
async def create(
    body: CompanyCreate,
    admin: Annotated[AuthenticatedUser, Depends(require_group_admin())],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> CompanyResponse:
    try:
        company = await create_company(
            db, body.code, body.name, admin.user,
            legal_name=body.legal_name, uen=body.uen, jurisdiction=body.jurisdiction,
            default_currency=body.default_currency,
        )
    except CompanyConflict as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except UnknownCurrency as e:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(e))
    await db.refresh(company)
    return _response(company, ["superadmin"])


async def _company_or_404(db: AsyncSession, code: str) -> Company:
    company = await get_company(db, code)
    if company is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Company '{code}' not found")
    return company


@router.patch("/{code}", response_model=CompanyResponse)
async def update(
    code: str,
    body: CompanyUpdate,
    admin: Annotated[AuthenticatedUser, Depends(require_group_admin())],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> CompanyResponse:
    """Rename, change the code, or deactivate (no one can act for an inactive company) / reactivate."""
    company = await _company_or_404(db, code)
    if body.code is not None and body.code != company.code:
        if await get_company(db, body.code) is not None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Company code '{body.code}' is taken")
        company.code = body.code
    if body.name is not None:
        company.name = body.name
    if body.is_active is not None:
        company.is_active = body.is_active
    try:
        async with db.begin_nested():  # a concurrent rename to the same code
            await db.flush()
    except IntegrityError:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Company code '{body.code}' is taken")
    await db.refresh(company)
    await set_company_context(db, company.id)
    await AuditService(db).log(
        action="company.update", entity_type="company", entity_id=company.id, actor_id=admin.id,
        input_data=body.model_dump(exclude_none=True),
    )
    roles = {m.company.id: [r.name for r in m.roles] for m in await list_memberships(db, admin.id, active_only=False)}
    return _response(company, roles.get(company.id, []))


@router.post("/{code}/members", response_model=CompanyResponse)
async def add_member(
    code: str,
    body: MemberAdd,
    admin: Annotated[AuthenticatedUser, Depends(require_group_admin())],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> CompanyResponse:
    """Give a user (yourself included) a role in any company of the group.

    A user who does not exist yet is created when name and password are given.
    """
    company = await _company_or_404(db, code)
    role = None
    if body.role is not None:
        role = (await db.execute(select(Role).where(Role.name == body.role))).scalar_one_or_none()
        if role is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Role '{body.role}' not found")
    user = await find_user_by_email(db, body.email)
    if role is None and not (body.reset_password and user is not None
                             and company.id in await member_company_ids(db, user.id)):
        raise HTTPException(status_code=422, detail="role is required, except to reset the password of a member (CLI: --role)")
    if user is not None and body.reset_password and user.id == admin.id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="To change your own password use POST /api/auth/password (CLI: acct auth change-password)",
        )
    created = reset = reactivated = False
    if user is not None and (body.name or (body.password and not body.reset_password)):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(f"{user.email} already has an account: name and password are only for new users. "
                    "Add it as it is (existing; CLI: --existing) if it is this person's own, or set a new "
                    "password first (reset_password; CLI: --reset-password --password ...)."),
        )
    if user is not None and body.reset_password:
        # A new password the person gets from the group admin; whoever knew the old one
        # (its creator, perhaps an admin of another company) is signed out everywhere.
        if not body.password:
            raise HTTPException(status_code=422, detail="reset_password needs password (CLI: --password)")
        user.password_hash = hash_password(body.password)
        reactivated = not user.is_active
        user.is_active = True
        await end_sessions(db, user)
        reset = True
        # Every company the account belongs to sees that its sessions ended (and that it is
        # active again, if one of them had deactivated it).
        for company_id in await member_company_ids(db, user.id) - {company.id}:
            await set_company_context(db, company_id)
            await AuditService(db).log(
                action="user.password_reset", entity_type="user", entity_id=user.id, actor_id=admin.id,
                input_data={"email": user.email, "reset_in": company.code, "reactivated": reactivated},
            )
    if user is not None and not reset and company.id not in await member_company_ids(db, user.id):
        # Whoever created this account set its password, perhaps an admin of another company
        # who registered this person's email first. Adding it as it is must be a choice.
        if not (body.existing or user.id == admin.id):  # adding yourself: your own account
            others = sorted(m.company.code for m in await list_memberships(db, user.id, active_only=False))
            where = f"member of: {', '.join(others)}" if others else "member of no company"
            state = "" if user.is_active else ", deactivated"
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(f"{user.email} already has an account ({where}{state}). Whoever set its password can "
                        "sign in as it. If it is this person's own account, add it as it is (existing; CLI: "
                        "--existing); otherwise set a new password first (reset_password + password; CLI: "
                        "--reset-password --password ...), which also reactivates it."),
            )
        elif not user.is_active:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"{user.email}'s account is deactivated; set a new password to reactivate it (CLI: --reset-password --password ...)",
            )
    if user is None:
        if not (body.name and body.password):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="User not found; pass name and password (CLI: --name, --password) to create them",
            )
        user = User(email=body.email.strip().lower(), name=body.name,
                    password_hash=hash_password(body.password), is_active=True)
        db.add(user)
        try:
            async with db.begin_nested():
                await db.flush()
        except IntegrityError:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="A user with this email already exists")
        created = True

    granted = role is not None and await grant_role(db, user.id, role.id, company.id)
    if granted or reset:
        await set_company_context(db, company.id)
        await AuditService(db).log(
            action="company.member_add" if granted else "user.password_reset", entity_type="user",
            entity_id=user.id, actor_id=admin.id,
            input_data={"company": company.code, "email": body.email, "role": role.name if role else None,
                        "created_user": created, "password_reset": reset, "reactivated": reactivated},
        )
    roles = {m.company.id: [r.name for r in m.roles] for m in await list_memberships(db, admin.id, active_only=False)}
    return _response(company, roles.get(company.id, []))
