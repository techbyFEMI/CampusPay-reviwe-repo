"""Store sanitized API failure events for admin drill-in."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d92a8b0c1f47"
down_revision: Union[str, Sequence[str], None] = "c541b0a7d4e2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "api_request_failures",
        sa.Column("failure_id", sa.String(), nullable=False),
        sa.Column("request_id", sa.String(length=32), nullable=False),
        sa.Column("method", sa.String(length=12), nullable=False),
        sa.Column("route", sa.String(length=240), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("duration_ms", sa.Float(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("failure_id"),
    )
    op.create_index(
        "ix_api_request_failures_request_id", "api_request_failures", ["request_id"]
    )
    op.create_index(
        "ix_api_request_failures_created", "api_request_failures", ["created_at"]
    )
    op.create_index(
        "ix_api_request_failures_route_status",
        "api_request_failures",
        ["route", "status_code", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_api_request_failures_route_status", table_name="api_request_failures")
    op.drop_index("ix_api_request_failures_created", table_name="api_request_failures")
    op.drop_index("ix_api_request_failures_request_id", table_name="api_request_failures")
    op.drop_table("api_request_failures")
