"""Refine ledger account types and enforce owner scopes.

Revision ID: e83d5b0f7c21
Revises: da7a20261016
Create Date: 2026-10-24
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e83d5b0f7c21"
down_revision: Union[str, Sequence[str], None] = "da7a20261016"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_ACCOUNT_TYPES = (
    "student_wallet",
    "rep_available",
    "rep_payout_in_progress",
    "platform_revenue",
    "cashback_obligation",
    "external_paystack",
)
_OWNER_SCOPED_TYPES = (
    "student_wallet",
    "rep_available",
    "rep_payout_in_progress",
    "cashback_obligation",
)
_SYSTEM_SCOPED_TYPES = ("platform_revenue", "external_paystack")


def _quoted(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def upgrade() -> None:
    bind = op.get_bind()
    is_postgresql = bind.dialect.name == "postgresql"

    if is_postgresql:
        # Rebuild the enum so the old rep_account value can be renamed while
        # adding payout and conditional cashback account types in one migration.
        op.execute("ALTER TYPE accounttype RENAME TO accounttype_previous")
        op.execute(
            "CREATE TYPE accounttype AS ENUM (" + _quoted(_ACCOUNT_TYPES) + ")"
        )
        op.execute(
            "ALTER TABLE ledger_accounts ALTER COLUMN account_type TYPE accounttype "
            "USING (CASE account_type::text "
            "WHEN 'rep_account' THEN 'rep_available' "
            "ELSE account_type::text END)::accounttype"
        )
        op.execute("DROP TYPE accounttype_previous")
    else:
        op.execute(
            "UPDATE ledger_accounts SET account_type = 'rep_available' "
            "WHERE account_type = 'rep_account'"
        )

    owner_constraint = (
        f"(account_type IN ({_quoted(_OWNER_SCOPED_TYPES)}) AND user_id IS NOT NULL) "
        f"OR (account_type IN ({_quoted(_SYSTEM_SCOPED_TYPES)}) AND user_id IS NULL)"
    )
    with op.batch_alter_table("ledger_accounts") as batch_op:
        batch_op.create_check_constraint("ck_ledger_account_owner_scope", owner_constraint)

    op.create_index(
        "uq_ledger_system_account_currency",
        "ledger_accounts",
        ["account_type", "currency"],
        unique=True,
        postgresql_where=sa.text("user_id IS NULL"),
        sqlite_where=sa.text("user_id IS NULL"),
    )

    if is_postgresql:
        op.execute(
            """
            CREATE FUNCTION assert_journal_balanced(target_journal_id text)
            RETURNS void
            LANGUAGE plpgsql
            AS $$
            DECLARE
                line_count bigint;
                debit_total numeric;
                credit_total numeric;
            BEGIN
                SELECT
                    COUNT(*),
                    COALESCE(SUM(amount_kobo) FILTER (WHERE entry_type::text = 'debit'), 0),
                    COALESCE(SUM(amount_kobo) FILTER (WHERE entry_type::text = 'credit'), 0)
                INTO line_count, debit_total, credit_total
                FROM journal_entries
                WHERE journal_id = target_journal_id;

                IF line_count < 2 OR debit_total <> credit_total THEN
                    RAISE EXCEPTION 'Journal must have at least two balanced entries'
                        USING ERRCODE = '23514',
                              CONSTRAINT = 'ck_journal_entries_journal_balanced';
                END IF;
            END;
            $$
            """
        )
        op.execute(
            """
            CREATE FUNCTION check_journal_balance_at_commit()
            RETURNS trigger
            LANGUAGE plpgsql
            AS $$
            BEGIN
                IF TG_TABLE_NAME = 'journals' THEN
                    PERFORM assert_journal_balanced(NEW.journal_id);
                ELSIF TG_OP = 'DELETE' THEN
                    PERFORM assert_journal_balanced(OLD.journal_id);
                ELSE
                    PERFORM assert_journal_balanced(NEW.journal_id);
                    IF TG_OP = 'UPDATE' AND OLD.journal_id <> NEW.journal_id THEN
                        PERFORM assert_journal_balanced(OLD.journal_id);
                    END IF;
                END IF;
                RETURN NULL;
            END;
            $$
            """
        )
        op.execute(
            """
            CREATE CONSTRAINT TRIGGER trg_journals_balanced
            AFTER INSERT OR UPDATE ON journals
            DEFERRABLE INITIALLY DEFERRED
            FOR EACH ROW EXECUTE FUNCTION check_journal_balance_at_commit()
            """
        )
        op.execute(
            """
            CREATE CONSTRAINT TRIGGER trg_journal_entries_balanced
            AFTER INSERT OR UPDATE OR DELETE ON journal_entries
            DEFERRABLE INITIALLY DEFERRED
            FOR EACH ROW EXECUTE FUNCTION check_journal_balance_at_commit()
            """
        )


def downgrade() -> None:
    bind = op.get_bind()
    is_postgresql = bind.dialect.name == "postgresql"

    op.drop_index("uq_ledger_system_account_currency", table_name="ledger_accounts")
    with op.batch_alter_table("ledger_accounts") as batch_op:
        batch_op.drop_constraint("ck_ledger_account_owner_scope", type_="check")

    if not op.get_context().as_sql:
        new_type_count = bind.execute(
            sa.text(
                "SELECT COUNT(*) FROM ledger_accounts "
                "WHERE account_type IN ('rep_payout_in_progress', 'cashback_obligation')"
            )
        ).scalar_one()
        if new_type_count:
            raise RuntimeError(
                "Cannot downgrade while payout-in-progress or cashback ledger accounts exist."
            )

    if is_postgresql:
        op.execute("DROP TRIGGER trg_journal_entries_balanced ON journal_entries")
        op.execute("DROP TRIGGER trg_journals_balanced ON journals")
        op.execute("DROP FUNCTION check_journal_balance_at_commit()")
        op.execute("DROP FUNCTION assert_journal_balanced(text)")

    if is_postgresql:
        op.execute("ALTER TYPE accounttype RENAME TO accounttype_previous")
        op.execute(
            "CREATE TYPE accounttype AS ENUM "
            "('student_wallet', 'rep_account', 'platform_revenue', 'external_paystack')"
        )
        op.execute(
            "ALTER TABLE ledger_accounts ALTER COLUMN account_type TYPE accounttype "
            "USING (CASE account_type::text "
            "WHEN 'rep_available' THEN 'rep_account' "
            "ELSE account_type::text END)::accounttype"
        )
        op.execute("DROP TYPE accounttype_previous")
    else:
        op.execute(
            "UPDATE ledger_accounts SET account_type = 'rep_account' "
            "WHERE account_type = 'rep_available'"
        )
