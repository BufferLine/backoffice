"""Company (legal entity) isolation enforced by Postgres.

Every company-scoped table has a ``company_id`` column and a row level security policy
that only shows and accepts rows of the company the current transaction acts for. Code
that forgets a ``WHERE company_id = ...`` therefore still cannot read or write another
company's records.

How a request is confined:

1. Every ORM transaction starts with ``SET LOCAL ROLE backoffice_tenant``. That role is
   neither superuser nor BYPASSRLS, so the policies apply even when the app logs in as
   the database owner or a superuser.
2. ``app.company_id`` is set (transaction-local) from ``session.info``. With no company
   it is empty, which matches no row: company data is invisible until a company is chosen.
3. Both are re-applied at the start of every transaction (``after_begin``), so commits in
   the middle of a request and transaction-mode poolers (pgbouncer) keep the context.
4. Composite foreign keys ``(company_id, x_id) -> parent(company_id, id)`` stop a row of
   one company from pointing at a row of another (FK checks do not go through RLS).

Tables listed in GLOBAL_TABLES are shared by all companies (users, roles, currencies...).
Any other table must be company-scoped; a test enforces this for new tables.
"""

import hashlib
import uuid
from typing import Iterable

from sqlalchemy import event, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.models.mixins import CURRENT_COMPANY_SQL, CompanyScoped

TENANT_ROLE = "backoffice_tenant"
COMPANY_SETTING = "app.company_id"
_INFO_KEY = "company_id"

# Shared by every company. Nothing here may hold a company's financial data.
GLOBAL_TABLES = frozenset({
    "alembic_version",
    "api_token_companies",
    "api_tokens",
    "companies",
    "currencies",
    "device_logins",
    "permissions",
    "role_permissions",
    "roles",
    "setup_tokens",
    "user_roles",
    "users",
})


# --- Session context -------------------------------------------------------------------


@event.listens_for(Session, "after_begin")
def _apply_company_context(session: Session, transaction, connection: Connection) -> None:
    connection.exec_driver_sql(f"SET LOCAL ROLE {TENANT_ROLE}")
    company_id = session.info.get(_INFO_KEY)
    connection.execute(
        text("SELECT set_config(:name, :value, true)"),
        {"name": COMPANY_SETTING, "value": str(company_id) if company_id else ""},
    )


@event.listens_for(Session, "before_flush")
def _stamp_company(session: Session, flush_context, instances) -> None:
    """Give new company-scoped rows the session's company; refuse them without one."""
    company_id = session.info.get(_INFO_KEY)
    for obj in session.new:
        if isinstance(obj, CompanyScoped) and obj.company_id is None:
            if company_id is None:
                raise RuntimeError(
                    f"Cannot create {type(obj).__name__} without a company: no company selected"
                )
            obj.company_id = company_id


def current_company_id(db: AsyncSession) -> uuid.UUID | None:
    return db.info.get(_INFO_KEY)


async def set_company_context(db: AsyncSession, company_id: uuid.UUID | None) -> None:
    """Make ``db`` act for ``company_id`` (None: for no company), from now on.

    Objects already loaded for another company stay in the session's identity map, so
    switch a session at most once; to work across companies, use one session per company.
    Not inside ``begin_nested()``: a savepoint rollback would undo the setting in Postgres
    but not here.
    """
    db.info[_INFO_KEY] = company_id
    if db.in_transaction():
        await db.execute(
            text("SELECT set_config(:name, :value, true)"),
            {"name": COMPANY_SETTING, "value": str(company_id) if company_id else ""},
        )


# --- Schema: role, policies, composite keys -------------------------------------------


async def missing_isolation(db, tenant_tables: Iterable[str]) -> list[str]:
    """Company tables without their isolation policy, or ["role <name>"] if the role is gone.

    Empty when every company table is protected. A restore onto a server without the
    tenant role drops the policies and grants silently; the app must not run like that.
    ``db``: an AsyncConnection (an ORM session would first SET ROLE to the missing role).
    """
    if not (await db.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": TENANT_ROLE})).first():
        return [f"role {TENANT_ROLE}"]
    rows = await db.execute(text(
        "SELECT tablename FROM pg_policies WHERE schemaname = 'public' AND policyname = 'company_isolation'"
    ))
    protected = {r[0] for r in rows}
    missing = set(tenant_tables) - protected
    # A restore with --no-privileges keeps the policies but not the role's table grants.
    ungranted = await db.execute(text(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND c.relname = ANY(:tables) "
        "AND NOT (has_table_privilege(:role, c.oid, 'SELECT') AND has_table_privilege(:role, c.oid, 'INSERT'))"
    ), {"tables": list((set(tenant_tables) | GLOBAL_TABLES) - {"alembic_version"}), "role": TENANT_ROLE})
    missing |= {f"{r[0]} (grants)" for r in ungranted}
    return sorted(missing)


def tenant_table_names(metadata) -> list[str]:
    return sorted(
        name for name, table in metadata.tables.items()
        if name not in GLOBAL_TABLES and "company_id" in table.c
    )


def _name(prefix: str, *parts: str) -> str:
    """Constraint name within Postgres' 63-byte limit, stable for the same inputs."""
    name = "_".join((prefix, *parts))
    if len(name) <= 63:
        return name
    digest = hashlib.sha1(name.encode()).hexdigest()[:8]
    return f"{name[:54]}_{digest}"


def _quote(ident: str) -> str:
    return '"' + ident.replace('"', '""') + '"'


def apply_tenant_security(conn: Connection, tenant_tables: Iterable[str], global_tables: Iterable[str]) -> None:
    """Create the tenant role, grants, policies and composite keys. Idempotent.

    Runs as the schema owner: from an alembic migration, or from the test setup.
    """
    tenant_tables = sorted(set(tenant_tables))
    global_tables = sorted(set(global_tables) - {"alembic_version"})
    existing = {
        row[0] for row in conn.execute(
            text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        )
    }

    conn.exec_driver_sql(f"""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{TENANT_ROLE}') THEN
                CREATE ROLE {TENANT_ROLE} NOLOGIN NOSUPERUSER NOBYPASSRLS;
            END IF;
        END
        $$;
    """)
    # The app must be able to SET ROLE to it. On Postgres 16+ a non-superuser with
    # CREATEROLE who creates a role gets only ADMIN OPTION on it (no SET), so check
    # and grant the SET option itself there.
    pg16 = conn.execute(text("SELECT current_setting('server_version_num')::int >= 160000")).scalar()
    can_set = conn.execute(
        text(f"SELECT pg_has_role(current_user, :role, '{'SET' if pg16 else 'MEMBER'}')"), {"role": TENANT_ROLE}
    ).scalar()
    if not can_set:
        conn.exec_driver_sql(f"GRANT {TENANT_ROLE} TO CURRENT_USER" + (" WITH SET TRUE" if pg16 else ""))

    conn.exec_driver_sql(f"GRANT USAGE ON SCHEMA public TO {TENANT_ROLE}")
    conn.exec_driver_sql(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {TENANT_ROLE}")
    conn.exec_driver_sql(f"GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public TO {TENANT_ROLE}")
    conn.exec_driver_sql(
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {TENANT_ROLE}"
    )
    conn.exec_driver_sql(
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO {TENANT_ROLE}"
    )
    if "alembic_version" in existing:
        conn.exec_driver_sql(f"REVOKE ALL ON alembic_version FROM {TENANT_ROLE}")

    for table in global_tables:
        if table not in existing:
            continue
        q = _quote(table)
        conn.exec_driver_sql(f"ALTER TABLE {q} ENABLE ROW LEVEL SECURITY")
        conn.exec_driver_sql(f"DROP POLICY IF EXISTS tenant_shared ON {q}")
        conn.exec_driver_sql(
            f"CREATE POLICY tenant_shared ON {q} FOR ALL TO {TENANT_ROLE} USING (true) WITH CHECK (true)"
        )

    for table in tenant_tables:
        q = _quote(table)
        conn.exec_driver_sql(f"ALTER TABLE {q} ENABLE ROW LEVEL SECURITY")
        conn.exec_driver_sql(f"DROP POLICY IF EXISTS company_isolation ON {q}")
        conn.exec_driver_sql(
            f"CREATE POLICY company_isolation ON {q} FOR ALL TO {TENANT_ROLE} "
            f"USING (company_id = {CURRENT_COMPANY_SQL}) "
            f"WITH CHECK (company_id = {CURRENT_COMPANY_SQL})"
        )

    _add_composite_keys(conn, tenant_tables)


def _constraint_exists(conn: Connection, name: str) -> bool:
    return bool(conn.execute(
        text("SELECT 1 FROM pg_constraint c JOIN pg_namespace n ON n.oid = c.connamespace "
             "WHERE n.nspname = 'public' AND c.conname = :name"),
        {"name": name},
    ).first())


def _add_composite_keys(conn: Connection, tenant_tables: list[str]) -> None:
    tenant = set(tenant_tables)
    # Every company-scoped table whose `id` another table points at gets UNIQUE (company_id, id).
    fks = conn.execute(text("""
        SELECT cl.relname AS child, a.attname AS col, pcl.relname AS parent, c.confdeltype::text AS on_delete
        FROM pg_constraint c
        JOIN pg_class cl ON cl.oid = c.conrelid
        JOIN pg_namespace n ON n.oid = cl.relnamespace
        JOIN pg_class pcl ON pcl.oid = c.confrelid
        JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
        JOIN pg_attribute pa ON pa.attrelid = c.confrelid AND pa.attnum = c.confkey[1]
        WHERE c.contype = 'f' AND n.nspname = 'public'
          AND cardinality(c.conkey) = 1 AND pa.attname = 'id'
        ORDER BY 1, 2
    """)).all()

    pairs = [(r.child, r.col, r.parent, r.on_delete) for r in fks
             if r.child in tenant and r.parent in tenant and r.col != "company_id"]
    for parent in sorted({p for _, _, p, _ in pairs}):
        name = _name("uq", parent, "company_id_id")
        if not _constraint_exists(conn, name):
            conn.exec_driver_sql(
                f"ALTER TABLE {_quote(parent)} ADD CONSTRAINT {_quote(name)} UNIQUE (company_id, id)"
            )
    for child, col, parent, on_delete in pairs:
        # Next to the existing single-column FK, adding the check that both rows belong to the
        # same company. It repeats that FK's ON DELETE action: Postgres fires a parent's FK
        # triggers in OID order, and a plain (NO ACTION) composite check that ran before the
        # single FK's cascade or SET NULL would refuse the delete. With the same action, either
        # order leaves the same result. SET NULL (col) keeps company_id (Postgres 15+).
        action = {"c": " ON DELETE CASCADE", "n": f" ON DELETE SET NULL ({_quote(col)})"}.get(on_delete, "")
        name = _name("fk", child, col, "company")
        current = conn.execute(
            text("SELECT confdeltype::text FROM pg_constraint WHERE conname = :name AND connamespace = 'public'::regnamespace"),
            {"name": name},
        ).scalar()
        wanted = on_delete if on_delete in ("c", "n") else "a"
        if current == wanted:
            continue
        if current is not None:  # built by an earlier version without the action
            conn.exec_driver_sql(f"ALTER TABLE {_quote(child)} DROP CONSTRAINT {_quote(name)}")
        conn.exec_driver_sql(
            f"ALTER TABLE {_quote(child)} ADD CONSTRAINT {_quote(name)} "
            f"FOREIGN KEY (company_id, {_quote(col)}) REFERENCES {_quote(parent)} (company_id, id){action}"
        )
