"""Add a separate clearing balance for new representative proceeds.

Revision ID: 4b9c7d2e6a11
Revises: 20261113_student_activity
Create Date: 2026-11-15
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "4b9c7d2e6a11"
down_revision: Union[str, Sequence[str], None] = "20261113_student_activity"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_ACCOUNT_TYPES = (
    "student_wallet",
    "rep_available",
    "rep_clearing",
    "rep_payout_in_progress",
    "platform_revenue",
    "cashback_obligation",
    "external_paystack",
)
_OWNER_TYPES = (
    "student_wallet",
    "rep_available",
    "rep_clearing",
    "rep_payout_in_progress",
    "cashback_obligation",
)
_SYSTEM_TYPES = ("platform_revenue", "external_paystack")


def _quoted(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def _drop_owner_constraint() -> None:
    with op.batch_alter_table("ledger_accounts") as batch:
        batch.drop_constraint("ck_ledger_account_owner_scope", type_="check")


def _create_owner_constraint(owner_types: tuple[str, ...]) -> None:
    with op.batch_alter_table("ledger_accounts") as batch:
        batch.create_check_constraint(
            "ck_ledger_account_owner_scope",
            f"(account_type IN ({_quoted(owner_types)}) AND user_id IS NOT NULL) "
            f"OR (account_type IN ({_quoted(_SYSTEM_TYPES)}) AND user_id IS NULL)",
        )


def upgrade() -> None:
    bind = op.get_bind()
    is_postgresql = bind.dialect.name == "postgresql"

    _drop_owner_constraint()
    if is_postgresql:
        op.execute("ALTER TYPE accounttype RENAME TO accounttype_previous")
        op.execute("CREATE TYPE accounttype AS ENUM (" + _quoted(_ACCOUNT_TYPES) + ")")
        op.execute(
            "ALTER TABLE ledger_accounts ALTER COLUMN account_type TYPE accounttype "
            "USING account_type::text::accounttype"
        )
        op.execute("DROP TYPE accounttype_previous")
    _create_owner_constraint(_OWNER_TYPES)

    op.add_column(
        "order",
        sa.Column("rep_proceeds_released_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_order_rep_proceeds_released_at",
        "order",
        ["rep_proceeds_released_at"],
    )
    # Existing proceeds already live in rep_available; treat them as legacy-cleared.
    op.execute(
        "UPDATE \"order\" SET rep_proceeds_released_at = created_at "
        "WHERE payment_status = 'approved'"
    )


def downgrade() -> None:
    bind = op.get_bind()
    if not op.get_context().as_sql:
        pending_accounts = bind.execute(
            sa.text(
                "SELECT COUNT(*) FROM ledger_accounts "
                "WHERE account_type::text = 'rep_clearing'"
            )
        ).scalar_one()
        if pending_accounts:
            raise RuntimeError(
                "Cannot remove rep_clearing while representative clearing accounts exist."
            )

    op.drop_index("ix_order_rep_proceeds_released_at", table_name="order")
    op.drop_column("order", "rep_proceeds_released_at")
    _drop_owner_constraint()

    if bind.dialect.name == "postgresql":
        previous_types = tuple(value for value in _ACCOUNT_TYPES if value != "rep_clearing")
        op.execute("ALTER TYPE accounttype RENAME TO accounttype_previous")
        op.execute(
            "CREATE TYPE accounttype AS ENUM (" + _quoted(previous_types) + ")"
        )
        op.execute(
            "ALTER TABLE ledger_accounts ALTER COLUMN account_type TYPE accounttype "
            "USING account_type::text::accounttype"
        )
        op.execute("DROP TYPE accounttype_previous")
    _create_owner_constraint(tuple(value for value in _OWNER_TYPES if value != "rep_clearing"))
