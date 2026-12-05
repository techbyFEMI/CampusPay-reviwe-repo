"""Add audited cashback runtime control and order cashback snapshots.

Revision ID: a7d4c1e90321
Revises: f3a4c7d82190
Create Date: 2026-10-26
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import uuid


revision: str = "a7d4c1e90321"
down_revision: Union[str, Sequence[str], None] = "f3a4c7d82190"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "feature_flags",
        sa.Column("flag_key", sa.String(length=64), nullable=False),
        sa.Column(
            "enabled", sa.Boolean(), server_default=sa.false(), nullable=False
        ),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("updated_by", sa.String(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "flag_key = 'cashback'", name="ck_feature_flags_supported_key"
        ),
        sa.CheckConstraint("version > 0", name="ck_feature_flags_version_positive"),
        sa.ForeignKeyConstraint(["updated_by"], ["user.user_id"]),
        sa.PrimaryKeyConstraint("flag_key"),
    )
    op.create_table(
        "feature_flag_audits",
        sa.Column("audit_id", sa.String(), nullable=False),
        sa.Column("flag_key", sa.String(length=64), nullable=False),
        sa.Column("previous_enabled", sa.Boolean(), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("changed_by", sa.String(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column(
            "changed_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "flag_key = 'cashback'", name="ck_feature_flag_audits_supported_key"
        ),
        sa.ForeignKeyConstraint(["changed_by"], ["user.user_id"]),
        sa.ForeignKeyConstraint(["flag_key"], ["feature_flags.flag_key"]),
        sa.PrimaryKeyConstraint("audit_id"),
    )
    op.create_index(
        "ix_feature_flag_audits_flag_key",
        "feature_flag_audits",
        ["flag_key"],
    )

    flags = sa.table(
        "feature_flags",
        sa.column("flag_key", sa.String),
        sa.column("enabled", sa.Boolean),
        sa.column("version", sa.Integer),
    )
    op.bulk_insert(
        flags,
        [{"flag_key": "cashback", "enabled": False, "version": 1}],
    )

    op.execute(
        sa.text(
            "INSERT INTO ledger_accounts "
            "(account_id, account_type, user_id, balance_kobo, currency, created_at) "
            "SELECT :account_id, 'platform_revenue', NULL, 0, 'NGN', CURRENT_TIMESTAMP "
            "WHERE NOT EXISTS (SELECT 1 FROM ledger_accounts "
            "WHERE account_type = 'platform_revenue' AND user_id IS NULL)"
        ).bindparams(account_id=str(uuid.uuid4()))
    )

    with op.batch_alter_table("order") as batch_op:
        batch_op.add_column(
            sa.Column(
                "cashback_kobo",
                sa.BigInteger(),
                server_default="0",
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column(
                "cashback_enabled",
                sa.Boolean(),
                server_default=sa.false(),
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column("cashback_policy_version", sa.String(length=32), nullable=True)
        )
        batch_op.create_check_constraint(
            "ck_orders_cashback_within_fee",
            "cashback_kobo >= 0 AND cashback_kobo <= fee_kobo",
        )
        batch_op.create_check_constraint(
            "ck_orders_fee_allocation_within_fee",
            "rep_share_kobo + campuspay_share_kobo + cashback_kobo <= fee_kobo",
        )


def downgrade() -> None:
    with op.batch_alter_table("order") as batch_op:
        batch_op.drop_constraint("ck_orders_fee_allocation_within_fee", type_="check")
        batch_op.drop_constraint("ck_orders_cashback_within_fee", type_="check")
        batch_op.drop_column("cashback_policy_version")
        batch_op.drop_column("cashback_enabled")
        batch_op.drop_column("cashback_kobo")

    op.drop_index("ix_feature_flag_audits_flag_key", table_name="feature_flag_audits")
    op.drop_table("feature_flag_audits")
    op.drop_table("feature_flags")
