"""Add durable account provisioning state for roster-based authentication.

Revision ID: f78a1c90b2d4
Revises: e14f7c2a9b30
Create Date: 2026-10-15
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "f78a1c90b2d4"
down_revision: Union[str, Sequence[str], None] = "e14f7c2a9b30"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    provisioning_status = postgresql.ENUM(
        "pending",
        "auth_user_created",
        "completed",
        "cleanup_required",
        name="provisioningstat",
        create_type=False,
    )
    provisioning_status.create(op.get_bind(), checkfirst=True)

    op.create_table(
        "account_provisionings",
        sa.Column("provisioning_id", sa.String(), nullable=False),
        sa.Column("matric_number", sa.String(), nullable=False),
        sa.Column("department_id", sa.String(), nullable=False),
        sa.Column(
            "role",
            postgresql.ENUM("Rep", "Student", "Admin", name="approles", create_type=False),
            nullable=False,
        ),
        sa.Column("full_name", sa.String(), nullable=False),
        sa.Column("email", sa.String(), nullable=False),
        sa.Column("phone", sa.String(), nullable=True),
        sa.Column("auth_user_id", sa.String(), nullable=True),
        sa.Column("status", provisioning_status, nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["department_id"],
            ["department.department_id"],
            name="fk_account_provisionings_department",
        ),
        sa.PrimaryKeyConstraint("provisioning_id"),
        sa.UniqueConstraint("auth_user_id", name="uq_account_provisionings_auth_user"),
        sa.UniqueConstraint("email", name="uq_account_provisionings_email"),
        sa.UniqueConstraint("matric_number", name="uq_account_provisionings_matric"),
    )


def downgrade() -> None:
    op.drop_table("account_provisionings")
    postgresql.ENUM(name="provisioningstat").drop(op.get_bind(), checkfirst=True)
