"""users: two-factor authentication with an authenticator app (TOTP, recovery codes)

Revision ID: 8d2e5f1a3b79
Revises: 7c1d9e4f2a68
Create Date: 2026-12-16
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import text
from sqlalchemy.dialects import postgresql

revision: str = "8d2e5f1a3b79"
down_revision: Union[str, None] = "7c1d9e4f2a68"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.get_bind().execute(text("SET LOCAL lock_timeout = '30s'"))
    op.add_column("users", sa.Column("totp_secret", sa.String(64), nullable=True))
    op.add_column("users", sa.Column("totp_enabled_at", postgresql.TIMESTAMP(timezone=True), nullable=True))
    op.add_column("users", sa.Column("totp_last_step", sa.BigInteger(), nullable=True))
    op.add_column("users", sa.Column("totp_recovery_hashes", postgresql.JSONB(), nullable=True))
    op.add_column("users", sa.Column("totp_failures", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("users", sa.Column("totp_locked_until", postgresql.TIMESTAMP(timezone=True), nullable=True))


def downgrade() -> None:
    for column in ("totp_locked_until", "totp_failures", "totp_recovery_hashes", "totp_last_step", "totp_enabled_at", "totp_secret"):
        op.drop_column("users", column)
