"""Add a durable single-dispatch claim for representative payouts."""

from alembic import op
import sqlalchemy as sa


revision = "a71c4ef30b28"
down_revision = "4b9c7d2e6a11"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "rep_payouts",
        sa.Column(
            "provider_dispatch_state",
            sa.String(length=20),
            server_default="ready",
            nullable=False,
        ),
    )
    # Existing transfers have already crossed the provider boundary. Keep
    # completed/reviewed rows from becoming eligible for another dispatch.
    op.execute(
        sa.text(
            "UPDATE rep_payouts SET provider_dispatch_state = 'complete' "
            "WHERE status IN ('pending', 'succeeded', 'failed', 'reversed', 'review_required')"
        )
    )
    # A reserved row predating this claim may already have been sent before a
    # process crash. Require reconciliation before any retry to avoid a second
    # transfer. New reservations use the model default 'ready'.
    op.execute(
        sa.text(
            "UPDATE rep_payouts SET provider_dispatch_state = 'in_progress' "
            "WHERE status = 'reserved'"
        )
    )
    op.execute(
        sa.text(
            "UPDATE rep_payouts SET provider_dispatch_state = 'uncertain' "
            "WHERE status = 'outcome_unknown'"
        )
    )


def downgrade() -> None:
    op.drop_column("rep_payouts", "provider_dispatch_state")
