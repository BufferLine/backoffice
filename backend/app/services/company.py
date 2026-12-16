"""Companies (legal entities of the group) and per-company membership."""

import re
import uuid
from dataclasses import dataclass, field

from sqlalchemy import delete, func, insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.company import Company, CompanySettings
from app.models.currency import Currency
from app.models.user import Role, User, user_roles
from app.services.audit import AuditService
from app.tenancy import set_company_context

CODE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")


class CompanyAccessError(Exception):
    """The user may not act for the requested company (HTTP 403)."""


class CompanySelectionRequired(Exception):
    """The user belongs to several companies and named none (HTTP 400)."""


class CompanyConflict(Exception):
    """A company with that code already exists (HTTP 409)."""


class UnknownCurrency(ValueError):
    """The default currency named for a new company does not exist."""


@dataclass
class Membership:
    company: Company
    roles: list[Role] = field(default_factory=list)


def code_from_name(name: str | None) -> str:
    code = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")[:32].strip("-")
    return code or "main"


def validate_code(code: str) -> str:
    code = code.strip().lower()
    if not CODE_RE.match(code):
        raise ValueError("Company code must be 1-32 lowercase letters, digits or '-', starting with a letter or digit")
    return code


async def list_memberships(db: AsyncSession, user_id: uuid.UUID, active_only: bool = True) -> list[Membership]:
    """The companies the user holds a role in, with those roles, ordered by code."""
    query = (
        select(Company, Role)
        .join(user_roles, user_roles.c.company_id == Company.id)
        .join(Role, Role.id == user_roles.c.role_id)
        .where(user_roles.c.user_id == user_id)
        .options(selectinload(Role.permissions))
        .order_by(Company.code, Role.name)
    )
    if active_only:
        query = query.where(Company.is_active.is_(True))
    by_company: dict[uuid.UUID, Membership] = {}
    for company, role in (await db.execute(query)).all():
        by_company.setdefault(company.id, Membership(company=company)).roles.append(role)
    return list(by_company.values())


def company_matches(company: Company, requested: str) -> bool:
    return requested.strip().lower() in (company.code, str(company.id))


async def resolve_membership(
    db: AsyncSession, user_id: uuid.UUID, requested: str | None, allowed: frozenset[uuid.UUID] | None = None
) -> Membership:
    """Pick the company a request acts for.

    Named (X-Company: code or id): it must be one the user belongs to. The same error is
    given whether the company does not exist or the user is not a member of it.
    Not named: the user's only company; several companies need a choice.
    ``allowed``: an API token's company filter; only those of the user's companies count.
    """
    every = await list_memberships(db, user_id, active_only=False)
    if allowed is not None:
        every = [m for m in every if m.company.id in allowed]
    memberships = [m for m in every if m.company.is_active]
    # Members may learn that their own company is inactive; others get the generic answer.
    inactive = [m.company.code for m in every if not m.company.is_active]
    if requested:
        for m in every:
            if company_matches(m.company, requested):
                if m.company.is_active:
                    return m
                raise CompanyAccessError(_inactive_message([m.company.code]))
        raise CompanyAccessError(f"No access to company '{requested}'")
    if len(memberships) == 1:
        return memberships[0]
    if not memberships:
        if inactive:
            raise CompanyAccessError(_inactive_message(inactive))
        if allowed is not None:
            raise CompanyAccessError("This API token's companies are no longer yours")
        raise CompanyAccessError("You are not a member of any company")
    codes = ", ".join(m.company.code for m in memberships)
    raise CompanySelectionRequired(
        f"You belong to several companies; choose one with the X-Company header "
        f"(CLI: acct --company CODE, or acct company use CODE). One of: {codes}"
    )


def _inactive_message(codes: list[str]) -> str:
    which = ", ".join(f"'{c}'" for c in codes)
    return (f"Company {which} is inactive: nobody can act for it until a group administrator "
            f"reactivates it (acct company update {codes[0]} --active)")


async def get_company(db: AsyncSession, code_or_id: str) -> Company | None:
    for company in (await db.execute(select(Company))).scalars():
        if company_matches(company, code_or_id):
            return company
    return None


async def list_companies(db: AsyncSession) -> list[Company]:
    return list((await db.execute(select(Company).order_by(Company.code))).scalars().all())


async def is_member(db: AsyncSession, user_id: uuid.UUID, company_id: uuid.UUID) -> bool:
    row = await db.execute(
        select(user_roles.c.user_id)
        .where(user_roles.c.user_id == user_id, user_roles.c.company_id == company_id)
        .limit(1)
    )
    return row.first() is not None


async def find_user_by_email(db: AsyncSession, email: str) -> User | None:
    """The account for an email, ignoring case (Bob@x.com and bob@x.com are one person)."""
    result = await db.execute(
        select(User).where(func.lower(User.email) == email.strip().lower()).order_by(User.created_at).limit(1)
    )
    return result.scalar_one_or_none()


async def member_company_ids(db: AsyncSession, user_id: uuid.UUID) -> set[uuid.UUID]:
    rows = await db.execute(select(user_roles.c.company_id).where(user_roles.c.user_id == user_id))
    return {r[0] for r in rows.all()}


async def roles_in_company(db: AsyncSession, user_id: uuid.UUID, company_id: uuid.UUID) -> list[Role]:
    result = await db.execute(
        select(Role)
        .join(user_roles, user_roles.c.role_id == Role.id)
        .where(user_roles.c.user_id == user_id, user_roles.c.company_id == company_id)
        .options(selectinload(Role.permissions))
        .order_by(Role.name)
    )
    return list(result.scalars().all())


async def grant_role(db: AsyncSession, user_id: uuid.UUID, role_id: uuid.UUID, company_id: uuid.UUID) -> bool:
    """Give the user a role in the company. False if they already had it."""
    exists = await db.execute(
        select(user_roles.c.user_id).where(
            user_roles.c.user_id == user_id,
            user_roles.c.role_id == role_id,
            user_roles.c.company_id == company_id,
        )
    )
    if exists.first() is not None:
        return False
    await db.execute(insert(user_roles).values(user_id=user_id, role_id=role_id, company_id=company_id))
    return True


async def revoke_role(db: AsyncSession, user_id: uuid.UUID, role_id: uuid.UUID, company_id: uuid.UUID) -> bool:
    result = await db.execute(
        delete(user_roles).where(
            user_roles.c.user_id == user_id,
            user_roles.c.role_id == role_id,
            user_roles.c.company_id == company_id,
        )
    )
    return result.rowcount > 0


async def create_company(
    db: AsyncSession,
    code: str,
    name: str,
    creator: User,
    *,
    legal_name: str | None = None,
    uen: str | None = None,
    jurisdiction: str = "SG",
    default_currency: str | None = None,
) -> Company:
    """Create a company with its settings and compliance tasks; the creator becomes its superadmin.

    Leaves ``db`` acting for the new company.
    """
    from app.services.task import seed_compliance_tasks

    code = validate_code(code)
    if await get_company(db, code) is not None:
        raise CompanyConflict(f"Company '{code}' already exists")

    if default_currency and await db.get(Currency, default_currency) is None:
        raise UnknownCurrency(f"Unknown currency '{default_currency}' (see acct settings currencies)")
    company = Company(code=code, name=name, is_active=True)
    try:
        async with db.begin_nested():  # a concurrent create with the same code
            db.add(company)
            await db.flush()
    except IntegrityError:
        raise CompanyConflict(f"Company '{code}' already exists")

    await set_company_context(db, company.id)
    db.add(CompanySettings(
        legal_name=legal_name or name,
        uen=uen,
        jurisdiction=jurisdiction,
        default_currency=default_currency,
    ))
    await db.flush()
    await seed_compliance_tasks(db)

    superadmin = (await db.execute(select(Role).where(Role.name == "superadmin"))).scalar_one_or_none()
    if superadmin is not None:
        await grant_role(db, creator.id, superadmin.id, company.id)

    await AuditService(db).log(
        action="company.create",
        entity_type="company",
        entity_id=company.id,
        actor_id=creator.id,
        input_data={"code": code, "name": name, "legal_name": legal_name, "uen": uen, "jurisdiction": jurisdiction},
    )
    return company


async def integration_company(db: AsyncSession) -> Company | None:
    """The company the server's integration credentials (env settings) belong to.

    INTEGRATIONS_COMPANY names it; unset, it is the first company created (on an
    upgraded system, the original one). It never moves to another company: adding
    companies leaves it where it is, and if it is deactivated integrations stop.
    """
    from app.config import settings

    if settings.INTEGRATIONS_COMPANY:
        company = next((c for c in await list_companies(db) if company_matches(c, settings.INTEGRATIONS_COMPANY)), None)
    else:
        company = (await db.execute(
            select(Company).order_by(Company.created_at, Company.code).limit(1)
        )).scalar_one_or_none()
    return company if company is not None and company.is_active else None
