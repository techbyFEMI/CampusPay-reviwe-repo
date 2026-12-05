"""Track student last active time for admin directory."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261113_student_activity"
down_revision: Union[str, Sequence[str], None] = "ee4216d9af30"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("user", sa.Column("last_active_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_user_last_active_at", "user", ["last_active_at"])


def downgrade() -> None:
    op.drop_index("ix_user_last_active_at", table_name="user")
    op.drop_column("user", "last_active_at")
