"""multi-company: companies, per-company membership, company_id + row level security

An existing single-company database becomes a group with one company: the company is
created from company_settings, every existing row is stamped with it, and every existing
role assignment becomes a membership of that company. Superadmins become group admins.

Revision ID: 3b7e1c9d5a20
Revises: 9a4c2e7b1d63
Create Date: 2026-12-16 12:00:00.000000

"""
import re
import uuid
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import text
from sqlalchemy.dialects import postgresql

revision: str = "3b7e1c9d5a20"
down_revision: Union[str, None] = "9a4c2e7b1d63"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

CURRENT_COMPANY_SQL = "NULLIF(current_setting('app.company_id', true), '')::uuid"

# Frozen at this revision. Later migrations that add a company-scoped table call
# app.tenancy.apply_tenant_security for it.
TENANT_TABLES = [
    "accounts", "audit_logs", "bank_transactions", "change_logs", "clients", "company_settings",
    "employees", "expenses", "export_packs", "files", "fx_conversions", "integration_configs",
    "integration_events", "integration_sync_states", "invoice_line_items", "invoice_payment_methods",
    "invoices", "journal_entries", "journal_lines", "loans", "payment_allocations", "payment_methods",
    "payments", "payroll_deductions", "payroll_runs", "recurring_commitments",
    "recurring_invoice_rules", "task_instances", "task_templates", "transactions",
]
GLOBAL_TABLES = [
    "api_token_companies", "api_tokens", "companies", "currencies", "permissions", "role_permissions", "roles",
    "setup_tokens", "user_roles", "users",
]

# (table, constraint, old columns, new columns)
UNIQUE_CONSTRAINTS = [
    ("invoices", "uq_invoices_invoice_number", ["invoice_number"]),
    ("invoices", "uq_invoices_idempotency_key", ["idempotency_key"]),
    ("payments", "uq_payments_idempotency_key", ["idempotency_key"]),
    ("payroll_runs", "uq_payroll_runs_idempotency_key", ["idempotency_key"]),
    ("bank_transactions", "uq_bank_transactions_source_tx", ["source", "source_tx_id"]),
    ("integration_events", "uq_integration_events_provider_event", ["provider", "provider_event_id"]),
    ("integration_sync_states", "uq_integration_sync_states_provider_cap_account", ["provider", "capability", "account_id"]),
    ("integration_configs", "uq_integration_configs_provider_key", ["provider", "config_key"]),
    ("export_packs", "uq_export_packs_month_version", ["month", "version"]),
]
# (table, index, column expression, partial condition)
PARTIAL_UNIQUE_INDEXES = [
    ("payments", "uq_payments_tx_hash_not_null", "tx_hash", "tx_hash IS NOT NULL"),
    ("payments", "uq_payments_tx_hash_lower", "lower(tx_hash)", "tx_hash IS NOT NULL"),
    ("payments", "uq_payments_reference_number_not_null", "reference_number", "reference_number IS NOT NULL"),
    ("payroll_runs", "uq_payroll_runs_document_number_not_null", "document_number", "document_number IS NOT NULL"),
]


def _company_code(name: str | None) -> str:
    code = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")[:32].strip("-")
    return code or "main"


def _has_rows(conn, table: str) -> bool:
    return conn.execute(text(f'SELECT EXISTS (SELECT 1 FROM "{table}")')).scalar()


# (child, column, parent, constraint name as in the models)
MISSING_FKS = [
    ("recurring_commitments", "account_id", "accounts", "fk_recurring_commitments_account_id"),
    ("recurring_commitments", "last_transaction_id", "transactions", "fk_recurring_commitments_last_transaction_id"),
    ("invoices", "recurring_rule_id", "recurring_invoice_rules", "fk_invoices_recurring_rule_id"),
    ("recurring_invoice_rules", "last_issued_invoice_id", "invoices", "fk_recurring_rules_last_invoice_id"),
]


def upgrade() -> None:
    conn = op.get_bind()
    # Fail instead of queueing every request behind a lock held by a still-running server.
    conn.execute(text("SET LOCAL lock_timeout = '30s'"))

    op.create_table(
        "companies",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("code", sa.String(32), nullable=False, unique=True),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", postgresql.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", postgresql.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    # An installed system (any user or any company data) becomes its first company.
    company_id = None
    if _has_rows(conn, "users") or any(_has_rows(conn, t) for t in TENANT_TABLES):
        legal_name = conn.execute(text("SELECT legal_name FROM company_settings LIMIT 1")).scalar()
        company_id = uuid.uuid4()
        conn.execute(
            text("INSERT INTO companies (id, code, name, is_active) VALUES (:id, :code, :name, true)"),
            {"id": company_id, "code": _company_code(legal_name), "name": legal_name or "Main company"},
        )

    for table in TENANT_TABLES:
        op.add_column(table, sa.Column("company_id", postgresql.UUID(as_uuid=True), nullable=True))
        if company_id is not None:
            conn.execute(text(f'UPDATE "{table}" SET company_id = :c'), {"c": company_id})
        op.alter_column(table, "company_id", nullable=False, server_default=sa.text(CURRENT_COMPANY_SQL))
        op.create_foreign_key(
            f"fk_{table}_company_id"[:63], table, "companies", ["company_id"], ["id"], ondelete="RESTRICT"
        )
        op.create_index(f"ix_{table}_company_id", table, ["company_id"])

    op.create_unique_constraint("uq_company_settings_company_id", "company_settings", ["company_id"])

    for table, name, cols in UNIQUE_CONSTRAINTS:
        op.drop_constraint(name, table, type_="unique")
        op.create_unique_constraint(name, table, ["company_id", *cols])
    for table, name, expr, where in PARTIAL_UNIQUE_INDEXES:
        op.execute(f"DROP INDEX IF EXISTS {name}")
        op.execute(f"CREATE UNIQUE INDEX {name} ON {table} (company_id, {expr}) WHERE {where}")

    # Membership: role assignments become per company.
    op.add_column("user_roles", sa.Column("company_id", postgresql.UUID(as_uuid=True), nullable=True))
    if company_id is not None:
        conn.execute(text("UPDATE user_roles SET company_id = :c"), {"c": company_id})
    op.alter_column("user_roles", "company_id", nullable=False)
    op.create_foreign_key(
        "fk_user_roles_company_id", "user_roles", "companies", ["company_id"], ["id"], ondelete="CASCADE"
    )
    op.drop_constraint("user_roles_pkey", "user_roles", type_="primary")
    op.create_primary_key("user_roles_pkey", "user_roles", ["user_id", "role_id", "company_id"])

    # Each API token gets a company filter; existing tokens keep the one company they reached.
    op.create_table(
        "api_token_companies",
        sa.Column("token_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("api_tokens.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("company_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("companies.id", ondelete="CASCADE"), primary_key=True),
    )
    if company_id is not None:
        conn.execute(
            text("INSERT INTO api_token_companies (token_id, company_id) SELECT id, :c FROM api_tokens"),
            {"c": company_id},
        )

    op.add_column(
        "users", sa.Column("is_group_admin", sa.Boolean(), nullable=False, server_default=sa.false())
    )
    conn.execute(text("""
        UPDATE users SET is_group_admin = true
        WHERE id IN (
            SELECT ur.user_id FROM user_roles ur JOIN roles r ON r.id = ur.role_id
            WHERE r.name = 'superadmin'
        )
    """))

    # Foreign keys the models declare but earlier migrations never created. Without them
    # there is nothing to pair a composite (company_id, ...) key with, so these columns
    # could point at another company's rows. Dangling ids (no such row) become NULL.
    for child, col, parent, name in MISSING_FKS:
        if conn.execute(text("SELECT 1 FROM pg_constraint WHERE conname = :n"), {"n": name}).first():
            continue
        conn.execute(text(
            f"UPDATE {child} SET {col} = NULL WHERE {col} IS NOT NULL "
            f"AND NOT EXISTS (SELECT 1 FROM {parent} p WHERE p.id = {child}.{col})"
        ))
        op.create_foreign_key(name, child, parent, [col], ["id"], ondelete="SET NULL")

    from app.tenancy import apply_tenant_security

    apply_tenant_security(conn, TENANT_TABLES, GLOBAL_TABLES)


def downgrade() -> None:
    conn = op.get_bind()
    if conn.execute(text("SELECT count(*) FROM companies")).scalar() > 1:
        raise RuntimeError("Cannot downgrade: more than one company exists")

    # Composite keys and policies added by apply_tenant_security.
    for row in conn.execute(text("""
        SELECT cl.relname, c.conname FROM pg_constraint c JOIN pg_class cl ON cl.oid = c.conrelid
        JOIN pg_namespace n ON n.oid = cl.relnamespace
        WHERE n.nspname = 'public' AND c.contype = 'f' AND c.conname LIKE 'fk\\_%\\_company%'
          AND cardinality(c.conkey) = 2
    """)).all():
        op.drop_constraint(row.conname, row.relname, type_="foreignkey")
    for row in conn.execute(text("""
        SELECT cl.relname, c.conname FROM pg_constraint c JOIN pg_class cl ON cl.oid = c.conrelid
        JOIN pg_namespace n ON n.oid = cl.relnamespace
        WHERE n.nspname = 'public' AND c.contype = 'u' AND c.conname LIKE 'uq\\_%company\\_id\\_id%'
    """)).all():
        op.drop_constraint(row.conname, row.relname, type_="unique")
    for child, _, _, name in MISSING_FKS:
        op.execute(f'ALTER TABLE "{child}" DROP CONSTRAINT IF EXISTS "{name}"')
    # RLS itself stays enabled, as d6e7f8a9b0c1 left it. The backoffice_tenant role
    # is kept: it is cluster-wide and other databases may still use it.
    for table in TENANT_TABLES:
        op.execute(f'DROP POLICY IF EXISTS company_isolation ON "{table}"')
    for table in GLOBAL_TABLES:
        op.execute(f'DROP POLICY IF EXISTS tenant_shared ON "{table}"')

    op.drop_column("users", "is_group_admin")
    op.drop_table("api_token_companies")
    op.drop_constraint("user_roles_pkey", "user_roles", type_="primary")
    op.drop_constraint("fk_user_roles_company_id", "user_roles", type_="foreignkey")
    op.drop_column("user_roles", "company_id")
    op.create_primary_key("user_roles_pkey", "user_roles", ["user_id", "role_id"])

    for table, name, expr, where in PARTIAL_UNIQUE_INDEXES:
        op.execute(f"DROP INDEX IF EXISTS {name}")
        op.execute(f"CREATE UNIQUE INDEX {name} ON {table} ({expr}) WHERE {where}")
    for table, name, cols in UNIQUE_CONSTRAINTS:
        op.drop_constraint(name, table, type_="unique")
        op.create_unique_constraint(name, table, cols)
    op.drop_constraint("uq_company_settings_company_id", "company_settings", type_="unique")

    for table in TENANT_TABLES:
        op.drop_index(f"ix_{table}_company_id", table_name=table)
        op.drop_constraint(f"fk_{table}_company_id"[:63], table, type_="foreignkey")
        op.drop_column(table, "company_id")
    op.drop_table("companies")
