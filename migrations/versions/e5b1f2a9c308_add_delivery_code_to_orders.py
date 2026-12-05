"""Add encrypted short delivery code to orders for QR fallback confirmation.

Revision ID: e5b1f2a9c308
Revises: d4f6a1b2c390
Create Date: 2026-10-28
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e5b1f2a9c308"
down_revision: Union[str, Sequence[str], None] = "d4f6a1b2c390"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Nullable so existing rows without a code are not rejected.
    # New orders always populate this column at placement time.
    op.add_column(
        "order",
        sa.Column("delivery_code_ciphertext", sa.String(length=128), nullable=True),
    )
    op.add_column(
        "order",
        sa.Column(
            "delivery_code_failed_attempts",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("order", "delivery_code_ciphertext")
    op.drop_column("order", "delivery_code_failed_attempts")
