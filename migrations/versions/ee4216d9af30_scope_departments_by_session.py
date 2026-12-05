"""Scope department records to an academic class/session.

Revision ID: ee4216d9af30
Revises: d92a8b0c1f47
Create Date: 2026-11-10
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "ee4216d9af30"
down_revision: Union[str, Sequence[str], None] = "d92a8b0c1f47"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "department_sessions",
        sa.Column("session_id", sa.String(), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("session_id"),
    )
    op.create_index(
        "ix_department_sessions_name", "department_sessions", ["name"], unique=True
    )

    op.add_column("department", sa.Column("session_id", sa.String(), nullable=True))
    op.create_foreign_key(
        "fk_department_session_id_department_sessions",
        "department",
        "department_sessions",
        ["session_id"],
        ["session_id"],
    )
    op.create_index("ix_department_session_id", "department", ["session_id"])

    # The former globally unique code index prevented the same programme from
    # being represented for a later class. Legacy rows keep a NULL session.
    inspector = sa.inspect(op.get_bind())
    for constraint in inspector.get_unique_constraints("department"):
        if constraint.get("column_names") == ["code"] and constraint.get("name"):
            op.drop_constraint(constraint["name"], "department", type_="unique")
    for index in inspector.get_indexes("department"):
        if (
            index.get("unique")
            and index.get("column_names") == ["code"]
            and not index.get("duplicates_constraint")
        ):
            op.drop_index(index["name"], table_name="department")
    op.create_index("ix_department_code", "department", ["code"])
    op.create_unique_constraint(
        "uq_department_code_session", "department", ["code", "session_id"]
    )


def downgrade() -> None:
    op.drop_constraint("uq_department_code_session", "department", type_="unique")
    op.drop_index("ix_department_code", table_name="department")
    op.create_index("ix_department_code", "department", ["code"], unique=True)
    op.drop_index("ix_department_session_id", table_name="department")
    op.drop_constraint(
        "fk_department_session_id_department_sessions", "department", type_="foreignkey"
    )
    op.drop_column("department", "session_id")
    op.drop_index("ix_department_sessions_name", table_name="department_sessions")
    op.drop_table("department_sessions")
