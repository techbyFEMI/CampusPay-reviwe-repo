"""Add admin observability, alerts and representative invitations."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "a71f9c32e4b1"
down_revision: Union[str, Sequence[str], None] = "e264435b0daa"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "rep_invitations",
        sa.Column("invitation_id", sa.String(), nullable=False),
        sa.Column("email", sa.String(), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("invited_by", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("redeeming_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["invited_by"], ["user.user_id"]),
        sa.PrimaryKeyConstraint("invitation_id"),
        sa.UniqueConstraint("token_hash"),
    )
    op.create_index("ix_rep_invitations_email", "rep_invitations", ["email"])

    op.create_table(
        "api_request_metrics",
        sa.Column("metric_id", sa.String(), nullable=False),
        sa.Column("bucket_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("method", sa.String(length=12), nullable=False),
        sa.Column("route", sa.String(length=240), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=False),
        sa.Column("request_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("total_duration_ms", sa.Float(), nullable=False, server_default="0"),
        sa.Column("max_duration_ms", sa.Float(), nullable=False, server_default="0"),
        sa.PrimaryKeyConstraint("metric_id"),
        sa.UniqueConstraint(
            "bucket_start", "method", "route", "status_code",
            name="uq_api_request_metric_bucket",
        ),
    )
    op.create_index("ix_api_request_metrics_bucket_start", "api_request_metrics", ["bucket_start"])

    op.create_table(
        "admin_alerts",
        sa.Column("alert_id", sa.String(), nullable=False),
        sa.Column("alert_key", sa.String(length=160), nullable=False),
        sa.Column("kind", sa.String(length=64), nullable=False),
        sa.Column("severity", sa.String(length=16), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("acknowledged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("acknowledged_by", sa.String(), nullable=True),
        sa.Column("email_sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["acknowledged_by"], ["user.user_id"]),
        sa.PrimaryKeyConstraint("alert_id"),
        sa.UniqueConstraint("alert_key"),
    )
    op.create_index("ix_admin_alerts_created_at", "admin_alerts", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_admin_alerts_created_at", table_name="admin_alerts")
    op.drop_table("admin_alerts")
    op.drop_index("ix_api_request_metrics_bucket_start", table_name="api_request_metrics")
    op.drop_table("api_request_metrics")
    op.drop_index("ix_rep_invitations_email", table_name="rep_invitations")
    op.drop_table("rep_invitations")
