"""Index order product lookups used by rep analytics.

Revision ID: c8b334a64de2
Revises: b7c2d94e1f06
Create Date: 2026-10-26
"""

from typing import Sequence, Union

from alembic import op


revision: str = "c8b334a64de2"
down_revision: Union[str, Sequence[str], None] = "b7c2d94e1f06"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index("ix_order_product_id", "order", ["product_id"])


def downgrade() -> None:
    op.drop_index("ix_order_product_id", table_name="order")
