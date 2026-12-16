"""device_logins: acct login in the browser (link and code, approved on the web)

Revision ID: 7c1d9e4f2a68
Revises: 5e8f2a7c4b91
Create Date: 2026-12-16
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import text
from sqlalchemy.dialects import postgresql

revision: str = "7c1d9e4f2a68"
down_revision: Union[str, None] = "5e8f2a7c4b91"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.get_bind().execute(text("SET LOCAL lock_timeout = '30s'"))
    op.create_table(
        "device_logins",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("device_code_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("user_code", sa.String(8), nullable=False, unique=True),
        sa.Column("client_name", sa.String(100), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
        sa.Column("user_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True),
        sa.Column("requester_ip", sa.String(64), nullable=True),
        sa.Column("token_version", sa.Integer(), nullable=True),
        sa.Column("last_polled_at", postgresql.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("expires_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("created_at", postgresql.TIMESTAMP(timezone=True), nullable=False,
                  server_default=sa.func.now()),
    )
    # Shared by all companies (app.tenancy.GLOBAL_TABLES); env.py grants the tenant role access.


def downgrade() -> None:
    op.drop_table("device_logins")
