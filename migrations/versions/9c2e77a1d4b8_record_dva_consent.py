"""Record Paystack DVA consent during account provisioning.

Revision ID: 9c2e77a1d4b8
Revises: f78a1c90b2d4
Create Date: 2026-10-16
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "9c2e77a1d4b8"
down_revision: Union[str, Sequence[str], None] = "f78a1c90b2d4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "account_provisionings",
        sa.Column(
            "dva_consent",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
    )
    op.add_column(
        "account_provisionings",
        sa.Column("dva_consent_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "account_provisionings",
        sa.Column("dva_consent_version", sa.String(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("account_provisionings", "dva_consent_version")
    op.drop_column("account_provisionings", "dva_consent_at")
    op.drop_column("account_provisionings", "dva_consent")
