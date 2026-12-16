import hashlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone

import bcrypt
from jose import JWTError, jwt
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import settings
from app.models.user import ApiToken, Permission, Role, User, api_token_companies, role_permissions, user_roles

ALGORITHM = "HS256"


# --- Password helpers ---

def hash_password(password: str) -> str:
    salt = bcrypt.gensalt()
    return bcrypt.hashpw(password.encode("utf-8"), salt).decode("utf-8")


def verify_password(plain: str, hashed: str) -> bool:
    return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))


# --- JWT helpers ---

# How a login was made ("amr", as in OpenID Connect): "pwd" the person typed their password;
# "device" approved in a browser for a program (acct login), which may not approve others.
AMR_PASSWORD = "pwd"
AMR_DEVICE = "device"


def create_access_token(user_id: uuid.UUID, version: int = 0, amr: str = AMR_PASSWORD) -> str:
    """Identity only: permissions depend on the company a request acts for, so they are
    loaded per request (app.api.deps) instead of being frozen into the token.
    ``version``: the user's token_version; the token stops working once it changes.
    ``amr``: how the login was made; refreshing keeps it."""
    expire = datetime.now(timezone.utc) + timedelta(
        minutes=settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES
    )
    payload = {
        "sub": str(user_id),
        "type": "access",
        "tv": version,
        "amr": amr,
        "exp": expire,
    }
    return jwt.encode(payload, settings.JWT_SECRET, algorithm=ALGORITHM)


def create_refresh_token(user_id: uuid.UUID, version: int = 0, amr: str = AMR_PASSWORD) -> str:
    expire = datetime.now(timezone.utc) + timedelta(
        days=settings.JWT_REFRESH_TOKEN_EXPIRE_DAYS
    )
    payload = {
        "sub": str(user_id),
        "type": "refresh",
        "tv": version,
        "amr": amr,
        "jti": str(uuid.uuid4()),
        "exp": expire,
    }
    return jwt.encode(payload, settings.JWT_SECRET, algorithm=ALGORITHM)


def token_is_current(payload: dict, user) -> bool:
    """False for a token issued before the user's password was reset or changed."""
    return payload.get("tv", 0) == user.token_version


async def end_sessions(db: AsyncSession, user) -> None:
    """Sign the user out everywhere: older access/refresh tokens and every API token stop working."""
    user.token_version = (user.token_version or 0) + 1
    await db.execute(
        update(ApiToken).where(ApiToken.user_id == user.id, ApiToken.revoked_at.is_(None))
        .values(revoked_at=datetime.now(timezone.utc))
    )


def verify_token(token: str) -> dict:
    """Decode and return JWT payload, raising JWTError on failure."""
    return jwt.decode(token, settings.JWT_SECRET, algorithms=[ALGORITHM])


# --- API token helpers ---

def _hash_api_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode()).hexdigest()


async def create_api_token(
    db: AsyncSession,
    user_id: uuid.UUID,
    name: str,
    company_ids: list[uuid.UUID],
    expires_at: datetime | None = None,
) -> tuple[str, ApiToken]:
    """Generate a raw token that may act for ``company_ids`` only (its company filter),
    store its hash, return (raw_token, ApiToken record)."""
    if not company_ids:
        raise ValueError("An API token needs at least one company")
    raw_token = secrets.token_urlsafe(32)
    token_hash = _hash_api_token(raw_token)

    api_token = ApiToken(
        user_id=user_id,
        token_hash=token_hash,
        name=name,
        expires_at=expires_at,
    )
    db.add(api_token)
    await db.flush()
    await db.execute(
        api_token_companies.insert(),
        [{"token_id": api_token.id, "company_id": c} for c in dict.fromkeys(company_ids)],
    )
    await db.refresh(api_token)
    return raw_token, api_token


async def api_token_company_ids(db: AsyncSession, token_id: uuid.UUID) -> frozenset[uuid.UUID]:
    """The token's company filter."""
    rows = await db.execute(
        select(api_token_companies.c.company_id).where(api_token_companies.c.token_id == token_id)
    )
    return frozenset(rows.scalars().all())


async def verify_api_token(db: AsyncSession, raw_token: str) -> ApiToken | None:
    """Verify raw API token, update last_used_at, return the token (user and company) or None."""
    token_hash = _hash_api_token(raw_token)
    result = await db.execute(
        select(ApiToken).where(ApiToken.token_hash == token_hash)
    )
    api_token = result.scalar_one_or_none()
    if api_token is None:
        return None
    if api_token.revoked_at is not None:
        return None
    now = datetime.now(timezone.utc)
    if api_token.expires_at is not None and api_token.expires_at < now:
        return None

    api_token.last_used_at = now
    await db.flush()
    return api_token


# --- User authentication ---

async def authenticate_user(db: AsyncSession, email: str, password: str) -> User | None:
    from app.services.company import find_user_by_email

    user = await find_user_by_email(db, email)
    if user is None:
        return None
    if not user.is_active:
        return None
    if not verify_password(password, user.password_hash):
        return None
    return user


async def get_user_permissions(db: AsyncSession, user_id: uuid.UUID, company_id: uuid.UUID) -> list[str]:
    """Return the 'domain:action' strings the user holds in one company."""
    result = await db.execute(
        select(Permission)
        .join(role_permissions, Permission.id == role_permissions.c.permission_id)
        .join(Role, Role.id == role_permissions.c.role_id)
        .join(user_roles, Role.id == user_roles.c.role_id)
        .where(user_roles.c.user_id == user_id, user_roles.c.company_id == company_id)
    )
    permissions = result.scalars().all()
    return sorted({f"{p.domain}:{p.action}" for p in permissions})


# --- Seed / bootstrap helpers ---

_DEFAULT_PERMISSIONS: list[tuple[str, str, str]] = [
    ("invoice", "read", "Read invoices"),
    ("invoice", "write", "Create and update invoices"),
    ("invoice", "backdate", "Issue invoices with a past issue date or a fixed invoice number"),
    ("payroll", "read", "Read payroll runs"),
    ("payroll", "write", "Create and update payroll runs"),
    ("payroll", "finalize", "Finalize payroll runs"),
    ("expense", "read", "Read expenses"),
    ("expense", "write", "Create and update expenses"),
    ("payment", "read", "Read payments"),
    ("payment", "write", "Create and update payments"),
    ("payment", "manage_wallets", "Set or change wallet/deposit addresses used to verify crypto receipts"),
    ("payment", "skip_verification", "Record a crypto receipt without on-chain verification"),
    ("export", "read", "Read exports"),
    ("export", "write", "Create exports"),
    ("admin", "manage_users", "Manage users"),
    ("admin", "manage_roles", "Manage roles"),
    ("integration", "read", "Read integration status and events"),
    ("integration", "write", "Trigger integration syncs and manage providers"),
    ("loan", "read", "Read loans"),
    ("loan", "write", "Create and update loans"),
    ("task", "read", "Read tasks and todo items"),
    ("task", "write", "Create, complete, and archive tasks"),
    ("journal", "read", "Read journal entries and trial balance"),
    ("journal", "write", "Create, confirm, and delete journal entries"),
    ("feedback", "send", "Send feedback about the backoffice to its maintainers"),
]

_DEFAULT_ROLES: list[tuple[str, str, list[str]]] = [
    (
        "superadmin",
        "Super administrator with full access",
        [f"{d}:{a}" for d, a, _ in _DEFAULT_PERMISSIONS],
    ),
    (
        "admin",
        "Administrator",
        [
            "invoice:read", "invoice:write", "invoice:backdate",
            "payroll:read", "payroll:write",
            "expense:read", "expense:write",
            "payment:read", "payment:write", "payment:manage_wallets", "payment:skip_verification",
            "export:read", "export:write",
            "admin:manage_users", "admin:manage_roles",
            "integration:read", "integration:write",
            "loan:read", "loan:write",
            "task:read", "task:write",
            "journal:read", "journal:write",
            "feedback:send",
        ],
    ),
    (
        "accountant",
        "Accountant with read/write on financial records",
        [
            "invoice:read", "invoice:write",
            "payroll:read", "payroll:write", "payroll:finalize",
            "expense:read", "expense:write",
            "payment:read", "payment:write",
            "export:read", "export:write",
            "loan:read", "loan:write",
            "task:read", "task:write",
            "journal:read", "journal:write",
            "feedback:send",
        ],
    ),
    (
        "viewer",
        "Read-only access to all financial records",
        [
            "invoice:read",
            "payroll:read",
            "expense:read",
            "payment:read",
            "export:read",
            "loan:read",
            "task:read",
            "journal:read",
            "feedback:send",
        ],
    ),
]


async def seed_permissions(db: AsyncSession) -> dict[str, Permission]:
    """Ensure all default permissions exist; return mapping of 'domain:action' → Permission."""
    result = await db.execute(select(Permission))
    existing = {f"{p.domain}:{p.action}": p for p in result.scalars().all()}

    for domain, action, description in _DEFAULT_PERMISSIONS:
        key = f"{domain}:{action}"
        if key not in existing:
            perm = Permission(domain=domain, action=action, description=description)
            db.add(perm)
            existing[key] = perm

    await db.flush()
    return existing


async def seed_roles(db: AsyncSession, permissions_map: dict[str, Permission]) -> None:
    """Ensure all default roles exist with correct permissions."""
    from app.models.user import role_permissions as rp_table

    result = await db.execute(select(Role))
    existing_roles = {r.name: r for r in result.scalars().all()}

    for role_name, description, perm_keys in _DEFAULT_ROLES:
        if role_name not in existing_roles:
            role = Role(name=role_name, description=description, is_system=True)
            db.add(role)
            await db.flush()
            existing_roles[role_name] = role

        role = existing_roles[role_name]

        # Get existing permission links via junction table
        existing_links = await db.execute(
            select(rp_table.c.permission_id).where(rp_table.c.role_id == role.id)
        )
        existing_perm_ids = {row[0] for row in existing_links.all()}

        for key in perm_keys:
            perm = permissions_map.get(key)
            if perm and perm.id not in existing_perm_ids:
                await db.execute(
                    rp_table.insert().values(role_id=role.id, permission_id=perm.id)
                )
                existing_perm_ids.add(perm.id)

    await db.flush()


async def create_superadmin(db: AsyncSession, email: str, password: str, company_id: uuid.UUID) -> None:
    """Create a group admin who is superadmin of ``company_id``, if the email is new."""
    result = await db.execute(select(User).where(func.lower(User.email) == email.strip().lower()))
    if result.scalar_one_or_none() is not None:
        return

    # Ensure superadmin role exists
    role_result = await db.execute(
        select(Role)
        .where(Role.name == "superadmin")
        .options(selectinload(Role.permissions))
    )
    superadmin_role = role_result.scalar_one_or_none()

    user = User(
        email=email,
        name="Super Admin",
        password_hash=hash_password(password),
        is_active=True,
        is_group_admin=True,
    )
    db.add(user)
    await db.flush()

    if superadmin_role is not None:
        # Use direct insert into junction table to avoid lazy-load issues
        from app.models.user import user_roles
        await db.execute(
            user_roles.insert().values(user_id=user.id, role_id=superadmin_role.id, company_id=company_id)
        )

    await db.flush()
