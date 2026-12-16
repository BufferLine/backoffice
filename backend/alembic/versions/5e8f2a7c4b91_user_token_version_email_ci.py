"""users: token_version (sessions end on password reset) and one account per email ignoring case

Revision ID: 5e8f2a7c4b91
Revises: 3b7e1c9d5a20
Create Date: 2026-12-16
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import text

revision: str = "5e8f2a7c4b91"
down_revision: Union[str, None] = "3b7e1c9d5a20"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    conn = op.get_bind()
    # Fail rather than queue behind (and block) a running server's transactions.
    conn.execute(text("SET LOCAL lock_timeout = '30s'"))
    op.add_column("users", sa.Column("token_version", sa.Integer(), nullable=False, server_default="0"))

    duplicates = conn.execute(text(
        "SELECT lower(email) AS email, count(*) AS n FROM users GROUP BY lower(email) HAVING count(*) > 1"
    )).all()
    if duplicates:
        listed = ", ".join(f"{r.email} ({r.n} accounts)" for r in duplicates)
        raise RuntimeError(
            "Emails must be unique ignoring case, but these differ only in case: " + listed
            + ". Merge or rename them (UPDATE users SET email = ... WHERE id = ...), then upgrade again."
        )
    op.create_index("uq_users_email_lower", "users", [text("lower(email)")], unique=True)


def downgrade() -> None:
    op.drop_index("uq_users_email_lower", table_name="users")
    op.drop_column("users", "token_version")
