"""Users of the current company.

Users are shared by the group (one login), but each company sees and manages only its
own members: a user is a member of a company while they hold a role there.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthenticatedUser, require_permission
from app.database import get_db
from app.models.user import Role, User, user_roles
from app.schemas.user import (
    RoleAssign,
    RoleResponse,
    UserCreate,
    UserResponse,
    UserUpdate,
)
from app.services import two_factor
from app.services.auth import AMR_PASSWORD
from app.services.audit import AuditService
from app.services.auth import end_sessions, hash_password
from app.tenancy import set_company_context
from app.services.company import find_user_by_email, grant_role, member_company_ids, revoke_role, roles_in_company

router = APIRouter()


async def _user_to_response(
    db: AsyncSession, user: User, company_id: uuid.UUID, roles: list[Role] | None = None
) -> UserResponse:
    if roles is None:
        roles = await roles_in_company(db, user.id, company_id)
    return UserResponse(
        id=user.id,
        email=user.email,
        name=user.name,
        is_active=user.is_active,
        roles=[
            RoleResponse(id=r.id, name=r.name, description=r.description, is_system=r.is_system)
            for r in roles
        ],
        two_factor_enabled=two_factor.enabled(user),
        created_at=user.created_at,
        updated_at=user.updated_at,
    )


async def _get_member(db: AsyncSession, user_id: uuid.UUID, company_id: uuid.UUID) -> User:
    """A member of the company; anyone else is 'not found' from this company's view."""
    result = await db.execute(
        select(User)
        .join(user_roles, user_roles.c.user_id == User.id)
        .where(User.id == user_id, user_roles.c.company_id == company_id)
        .limit(1)
    )
    user = result.scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return user


async def _get_role(db: AsyncSession, role_id: uuid.UUID) -> Role:
    role = (await db.execute(select(Role).where(Role.id == role_id))).scalar_one_or_none()
    if role is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Role not found")
    return role


@router.post("/invite", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def invite_user(
    body: UserCreate,
    current_user: Annotated[AuthenticatedUser, Depends(require_permission("admin:manage_users"))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> UserResponse:
    """Create a new user in this company. Existing accounts are added by a group administrator
    (POST /api/companies/{code}/members), who sees whose account it is first."""
    company_id = current_user.company_id
    if body.role_id and "admin:manage_roles" not in current_user.permissions:
        # Giving a role is manage_roles' job, as in assign_role; otherwise managing users
        # alone could create a superadmin and sign in as them.
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient permissions")
    role = await _get_role(db, body.role_id) if body.role_id else None

    user = await find_user_by_email(db, body.email)
    if user is not None:
        # The same answer whether or not the email is used in another company (emails are
        # compared ignoring case, so Bob@x.com cannot shadow bob@x.com).
        detail = "A user with this email already exists"
        if current_user.is_group_admin:
            detail += ("; add the existing account with: acct company add-member CODE --email ... --role ... "
                       "(--existing or --reset-password)")
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)
    else:
        if body.password is None:
            raise HTTPException(status_code=422, detail="password is required for a new user")
        if role is None and not current_user.is_group_admin:
            # A user with no role belongs to no company; only group admins may leave one so.
            raise HTTPException(status_code=422, detail="role_id is required: a new user joins this company with a role")
        user = User(
            email=body.email.strip().lower(),
            name=body.name,
            password_hash=hash_password(body.password),
            is_active=True,
        )
        db.add(user)
        await db.flush()

    if role is not None:
        await grant_role(db, user.id, role.id, company_id)
    await AuditService(db).log(
        action="user.invite", entity_type="user", entity_id=user.id, actor_id=current_user.id,
        input_data={"email": body.email, "role": role.name if role else None},
    )
    return await _user_to_response(db, user, company_id)


@router.get("", response_model=list[UserResponse])
async def list_users(
    current_user: Annotated[AuthenticatedUser, Depends(require_permission("admin:manage_users"))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> list[UserResponse]:
    result = await db.execute(
        select(User)
        .where(User.id.in_(select(user_roles.c.user_id).where(user_roles.c.company_id == current_user.company_id)))
        .order_by(User.created_at)
    )
    users = result.scalars().all()
    # Everyone's roles here in one query, not one per user.
    rows = await db.execute(
        select(user_roles.c.user_id, Role)
        .join(Role, Role.id == user_roles.c.role_id)
        .where(user_roles.c.company_id == current_user.company_id)
        .order_by(Role.name)
    )
    roles: dict[uuid.UUID, list[Role]] = {}
    for user_id, role in rows.all():
        roles.setdefault(user_id, []).append(role)
    return [await _user_to_response(db, u, current_user.company_id, roles.get(u.id, [])) for u in users]


@router.get("/roles", response_model=list[RoleResponse])
async def list_roles(
    current_user: Annotated[AuthenticatedUser, Depends(require_permission("admin:manage_users"))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> list[RoleResponse]:
    """The roles that can be given (shared by every company)."""
    return list((await db.execute(select(Role).order_by(Role.name))).scalars().all())


@router.get("/{user_id}", response_model=UserResponse)
async def get_user(
    user_id: uuid.UUID,
    current_user: Annotated[AuthenticatedUser, Depends(require_permission("admin:manage_users"))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> UserResponse:
    user = await _get_member(db, user_id, current_user.company_id)
    return await _user_to_response(db, user, current_user.company_id)


@router.patch("/{user_id}", response_model=UserResponse)
async def update_user(
    user_id: uuid.UUID,
    body: UserUpdate,
    current_user: Annotated[AuthenticatedUser, Depends(require_permission("admin:manage_users"))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> UserResponse:
    user = await _get_member(db, user_id, current_user.company_id)

    # A user's account (name, active) is shared by every company they work for: only a
    # group admin changes it for someone who also works elsewhere, or for a group admin.
    # To remove someone from this company only, remove their roles here.
    shared = bool(await member_company_ids(db, user.id) - {current_user.company_id}) or user.is_group_admin
    changes_account = (body.is_active is not None and body.is_active != user.is_active) or (
        body.name is not None and body.name != user.name
    )
    if changes_account and shared and not current_user.is_group_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This user's account is shared with other companies (or is a group administrator); "
                   "remove their roles here instead, or ask a group administrator",
        )
    if body.is_active is not None:
        if user.is_active and not body.is_active:
            await end_sessions(db, user)  # also on reactivation, old sessions stay ended
        user.is_active = body.is_active
    if body.name is not None:
        user.name = body.name

    await db.flush()
    await db.refresh(user)
    await AuditService(db).log(
        action="user.update", entity_type="user", entity_id=user.id, actor_id=current_user.id,
        input_data=body.model_dump(exclude_none=True),
    )
    if changes_account:
        # The account is shared: every company the person works for keeps the record.
        for company_id in await member_company_ids(db, user.id) - {current_user.company_id}:
            await set_company_context(db, company_id)
            await AuditService(db).log(
                action="user.update", entity_type="user", entity_id=user.id, actor_id=current_user.id,
                input_data=body.model_dump(exclude_none=True),
            )
        await set_company_context(db, current_user.company_id)
    return await _user_to_response(db, user, current_user.company_id)


@router.post("/{user_id}/2fa/reset", response_model=UserResponse)
async def reset_two_factor(
    user_id: uuid.UUID,
    current_user: Annotated[AuthenticatedUser, Depends(require_permission("admin:manage_users"))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> UserResponse:
    """Turn off someone's two-factor authentication: they lost their phone and their recovery
    codes. They sign in with their password alone, and should turn it on again. Like the account
    itself, a shared account (or a group administrator's) is reset by a group administrator."""
    # Not from an API token or a program's login: with someone's password, that would be a
    # way around their second factor (or your own).
    if current_user.token_companies is not None or current_user.amr != AMR_PASSWORD:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="Resetting two-factor authentication needs a login with your password (web)")
    user = await _get_member(db, user_id, current_user.company_id)
    if user.id == current_user.id:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail="Turn off your own two-factor authentication in Settings (password and code)")
    shared = bool(await member_company_ids(db, user.id) - {current_user.company_id}) or user.is_group_admin
    if shared and not current_user.is_group_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This user's account is shared with other companies (or is a group administrator): "
                   "ask a group administrator",
        )
    if not two_factor.enabled(user):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Two-factor authentication is not on")
    two_factor.turn_off(user)
    await db.flush()
    for company_id in await member_company_ids(db, user.id):
        await set_company_context(db, company_id)
        await AuditService(db).log(
            action="user.2fa_reset", entity_type="user", entity_id=user.id, actor_id=current_user.id,
            input_data={"email": user.email},
        )
    await set_company_context(db, current_user.company_id)
    return await _user_to_response(db, user, current_user.company_id)


@router.post("/{user_id}/roles", response_model=UserResponse)
async def assign_role(
    user_id: uuid.UUID,
    body: RoleAssign,
    current_user: Annotated[AuthenticatedUser, Depends(require_permission("admin:manage_roles"))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> UserResponse:
    """Give a member of this company another role. Bringing in someone who is not a member
    is add-member's job (a group admin, who is shown whose account it is first)."""
    user = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    memberships = await member_company_ids(db, user_id) if user is not None else set()
    if user is None or current_user.company_id not in memberships:
        # A group admin may give a first role to an active account in no company: only a
        # group admin can create one (invite without a role); removing an account's last
        # role deactivates it. An account of another company goes through add-member,
        # which shows whose account it is and asks for --existing or --reset-password.
        if user is not None and current_user.is_group_admin and not memberships and user.is_active:
            pass
        elif user is not None and current_user.is_group_admin:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Not a member of this company: add them with acct company add-member CODE --email ... "
                       "(--existing or --reset-password)",
            )
        else:  # not a member here: as if they did not exist
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    role = await _get_role(db, body.role_id)

    if await grant_role(db, user.id, role.id, current_user.company_id):
        await AuditService(db).log(
            action="user.role_assign", entity_type="user", entity_id=user.id, actor_id=current_user.id,
            input_data={"role": role.name},
        )
    return await _user_to_response(db, user, current_user.company_id)


@router.delete("/{user_id}/roles/{role_id}", response_model=UserResponse)
async def remove_role(
    user_id: uuid.UUID,
    role_id: uuid.UUID,
    current_user: Annotated[AuthenticatedUser, Depends(require_permission("admin:manage_roles"))],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> UserResponse:
    user = await _get_member(db, user_id, current_user.company_id)
    if user.is_group_admin and not current_user.is_group_admin:
        # Otherwise a company admin could lock the group's administrator out of the company.
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only a group administrator changes a group administrator's roles",
        )
    if not await revoke_role(db, user.id, role_id, current_user.company_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Role not assigned to this user",
        )
    # Left in no company: deactivate the account, so an account its creator knows the
    # password of cannot wait, unseen, to be added to another company. (A group admin
    # needs no company to act.) Bringing it back takes add-member with a new password.
    deactivated = False
    if not user.is_group_admin and not await member_company_ids(db, user.id):
        user.is_active = False
        await end_sessions(db, user)
        deactivated = True
    await AuditService(db).log(
        action="user.role_remove", entity_type="user", entity_id=user.id, actor_id=current_user.id,
        input_data={"role_id": str(role_id), "account_deactivated": deactivated},
    )
    return await _user_to_response(db, user, current_user.company_id)
