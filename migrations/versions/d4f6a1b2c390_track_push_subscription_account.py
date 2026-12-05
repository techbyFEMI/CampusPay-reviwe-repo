"""Track which user currently owns each browser push subscription.

Revision ID: d4f6a1b2c390
Revises: c8b334a64de2
Create Date: 2026-10-26
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d4f6a1b2c390"
down_revision: Union[str, Sequence[str], None] = "c8b334a64de2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "push_subscriptions",
        sa.Column("associated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(
        sa.text(
            "UPDATE push_subscriptions "
            "SET associated_at = COALESCE(created_at, CURRENT_TIMESTAMP)"
        )
    )
    op.alter_column("push_subscriptions", "associated_at", nullable=False)


def downgrade() -> None:
    op.drop_column("push_subscriptions", "associated_at")
