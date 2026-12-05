"""Track Paystack DVA assignment separately from account access state.

Revision ID: da7a20261016
Revises: 9c2e77a1d4b8
Create Date: 2026-10-16
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "da7a20261016"
down_revision: Union[str, Sequence[str], None] = "9c2e77a1d4b8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    dva_status = postgresql.ENUM(
        "pending",
        "assigned",
        "failed",
        "review_required",
        name="dva_provisioning_status",
        create_type=False,
    )
    dva_status.create(bind, checkfirst=True)

    op.alter_column("account", "bank_account_number", nullable=True)
    op.alter_column("account", "bank_name", nullable=True)
    op.add_column(
        "account",
        sa.Column(
            "dva_status",
            dva_status,
            nullable=False,
            server_default="pending",
        ),
    )
    op.add_column("account", sa.Column("provider_error", sa.String(), nullable=True))
    op.add_column(
        "account", sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("account", "assigned_at")
    op.drop_column("account", "provider_error")
    op.drop_column("account", "dva_status")
    op.alter_column("account", "bank_name", nullable=False)
    op.alter_column("account", "bank_account_number", nullable=False)
    postgresql.ENUM(name="dva_provisioning_status").drop(
        op.get_bind(), checkfirst=True
    )
