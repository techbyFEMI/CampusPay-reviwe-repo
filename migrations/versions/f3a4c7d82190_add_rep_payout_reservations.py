"""Add rep payout reservation records.

Revision ID: f3a4c7d82190
Revises: e83d5b0f7c21
Create Date: 2026-10-24
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f3a4c7d82190"
down_revision: Union[str, Sequence[str], None] = "e83d5b0f7c21"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


payoutmode = sa.Enum("exact_amount", "withdraw_all", name="payoutmode")
payoutstatus = sa.Enum(
    "reserved",
    "pending",
    "outcome_unknown",
    "succeeded",
    "failed",
    "reversed",
    "review_required",
    name="payoutstatus",
)


def upgrade() -> None:
    op.create_table(
        "rep_payouts",
        sa.Column("payout_id", sa.String(), nullable=False),
        sa.Column("rep_id", sa.String(), nullable=False),
        sa.Column("available_account_id", sa.String(), nullable=False),
        sa.Column("in_progress_account_id", sa.String(), nullable=False),
        sa.Column("provider_reference", sa.String(length=50), nullable=False),
        sa.Column("recipient_code", sa.String(), nullable=False),
        sa.Column("recipient_name", sa.String(), nullable=False),
        sa.Column("recipient_bank_name", sa.String(), nullable=False),
        sa.Column("recipient_account_last4", sa.String(length=4), nullable=False),
        sa.Column("mode", payoutmode, nullable=False),
        sa.Column("principal_kobo", sa.BigInteger(), nullable=False),
        sa.Column("transfer_fee_kobo", sa.BigInteger(), nullable=False),
        sa.Column("stamp_duty_kobo", sa.BigInteger(), nullable=False),
        sa.Column("total_debit_kobo", sa.BigInteger(), nullable=False),
        sa.Column(
            "status",
            payoutstatus,
            server_default="reserved",
            nullable=False,
        ),
        sa.Column("provider_transfer_code", sa.String(), nullable=True),
        sa.Column("failure_reason", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "principal_kobo > 0", name="ck_rep_payout_principal_positive"
        ),
        sa.CheckConstraint(
            "transfer_fee_kobo >= 0 AND stamp_duty_kobo >= 0",
            name="ck_rep_payout_costs_non_negative",
        ),
        sa.CheckConstraint(
            "total_debit_kobo = principal_kobo + transfer_fee_kobo + stamp_duty_kobo",
            name="ck_rep_payout_total_matches_components",
        ),
        sa.ForeignKeyConstraint(
            ["available_account_id"], ["ledger_accounts.account_id"]
        ),
        sa.ForeignKeyConstraint(
            ["in_progress_account_id"], ["ledger_accounts.account_id"]
        ),
        sa.ForeignKeyConstraint(["rep_id"], ["user.user_id"]),
        sa.PrimaryKeyConstraint("payout_id"),
        sa.UniqueConstraint(
            "provider_reference", name="uq_rep_payout_provider_reference"
        ),
    )
    op.create_index("ix_rep_payouts_rep_id", "rep_payouts", ["rep_id"])


def downgrade() -> None:
    op.drop_index("ix_rep_payouts_rep_id", table_name="rep_payouts")
    op.drop_table("rep_payouts")
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        payoutstatus.drop(bind, checkfirst=True)
        payoutmode.drop(bind, checkfirst=True)
