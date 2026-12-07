"""integration_sync_states.last_failed_at: pace retries of a failing sync

Revision ID: 9a4c2e7b1d63
Revises: 8e3f1c5a9b27
Create Date: 2026-12-07 12:00:00.000000

A sync used to stop for good after 5 consecutive failures, because only a success
reset the counter and no attempt was made any more. It now retries once per
cooldown, measured from this timestamp. Existing rows start NULL, so a paused
sync gets one attempt right after the upgrade.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '9a4c2e7b1d63'
down_revision: Union[str, None] = '8e3f1c5a9b27'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        'integration_sync_states',
        sa.Column('last_failed_at', sa.TIMESTAMP(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column('integration_sync_states', 'last_failed_at')
