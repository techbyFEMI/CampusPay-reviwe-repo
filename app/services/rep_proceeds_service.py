"""Move representative proceeds from clearing to payout-eligible funds."""

from datetime import datetime, timedelta, timezone

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.ledger import JournalDraft, LedgerLineDraft
from app.models.enums import accounttype, entrytype, paymentstat
from app.models.ledger import LedgerAccount
from app.models.orders import orders
from app.repositories.ledger import LedgerRepository
from app.services.ledger_service import LedgerService


REP_PROCEEDS_CLEARING_PERIOD = timedelta(hours=24)


class RepProceedsService:
    def __init__(self, session: AsyncSession, ledger_repository: LedgerRepository):
        self.session = session
        self.ledger_repository = ledger_repository
        self.ledger_service = LedgerService(ledger_repository)

    async def release_matured(self, rep_id: str) -> int:
        """Release eligible order proceeds once, atomically, before payout reads."""
        now = datetime.now(timezone.utc)
        cutoff = now - REP_PROCEEDS_CLEARING_PERIOD
        result = await self.session.execute(
            select(orders)
            .where(
                orders.rep_id == rep_id,
                orders.payment_status == paymentstat.approved,
                orders.created_at <= cutoff,
                orders.rep_proceeds_released_at.is_(None),
            )
            .order_by(orders.created_at, orders.order_id)
            .with_for_update(skip_locked=True)
        )
        matured_orders = list(result.scalars().all())
        if not matured_orders:
            return 0

        clearing = await self.ledger_repository.get_user_account(
            accounttype.rep_clearing, rep_id, for_update=True
        )
        available = await self.ledger_repository.get_user_account(
            accounttype.rep_available, rep_id, for_update=True
        )
        if clearing is None:
            raise RuntimeError("Representative clearing ledger account is missing.")
        if available is None:
            available = LedgerAccount(
                account_type=accounttype.rep_available,
                user_id=rep_id,
                balance_kobo=0,
                currency="NGN",
            )
            self.ledger_repository.add_account(available)
            await self.session.flush()

        for order in matured_orders:
            await self.ledger_service.post(
                JournalDraft(
                    reference=f"order:{order.order_id}:rep_proceeds_clearance",
                    reason="rep_proceeds_cleared",
                    lines=(
                        LedgerLineDraft(
                            account_id=clearing.account_id,
                            entry_type=entrytype.debit,
                            amount_kobo=order.item_price_kobo,
                        ),
                        LedgerLineDraft(
                            account_id=available.account_id,
                            entry_type=entrytype.credit,
                            amount_kobo=order.item_price_kobo,
                        ),
                    ),
                )
            )
            order.rep_proceeds_released_at = now

        await self.session.commit()
        return len(matured_orders)

    async def balance(self, rep_id: str) -> dict:
        await self.release_matured(rep_id)
        available = await self.ledger_repository.get_user_account(
            accounttype.rep_available, rep_id
        )
        clearing = await self.ledger_repository.get_user_account(
            accounttype.rep_clearing, rep_id
        )
        payout_processing = await self.ledger_repository.get_user_account(
            accounttype.rep_payout_in_progress, rep_id
        )
        approved = orders.payment_status == paymentstat.approved
        uncleared = orders.rep_proceeds_released_at.is_(None)
        proceeds_summary = await self.session.execute(
            select(
                func.coalesce(
                    func.sum(case((approved, orders.item_price_kobo), else_=0)), 0
                ).label("lifetime_earned_kobo"),
                func.min(case((approved & uncleared, orders.created_at))).label(
                    "next_uncleared_purchase_at"
                ),
                func.max(case((approved & uncleared, orders.created_at))).label(
                    "latest_uncleared_purchase_at"
                ),
            ).where(orders.rep_id == rep_id)
        )
        summary = proceeds_summary.one()
        next_release_at = (
            summary.next_uncleared_purchase_at + REP_PROCEEDS_CLEARING_PERIOD
            if summary.next_uncleared_purchase_at is not None
            else None
        )
        latest_release_at = (
            summary.latest_uncleared_purchase_at + REP_PROCEEDS_CLEARING_PERIOD
            if summary.latest_uncleared_purchase_at is not None
            else None
        )
        available_kobo = available.balance_kobo if available else 0
        clearing_kobo = clearing.balance_kobo if clearing else 0
        payout_processing_kobo = (
            payout_processing.balance_kobo if payout_processing else 0
        )
        return {
            # Lifetime earnings follow approved orders, so a completed payout
            # moves money out of the current balance buckets without reducing
            # what the rep has earned since joining.
            "earned_balance_kobo": int(summary.lifetime_earned_kobo or 0),
            "clearing_balance_kobo": clearing_kobo,
            "available_balance_kobo": available_kobo,
            # Submitted payout transfers remain in progress until Paystack
            # confirms success or failure. Clearing proceeds are reported
            # separately above and must not be counted as payout transfers.
            "in_progress_balance_kobo": payout_processing_kobo,
            "payout_processing_balance_kobo": payout_processing_kobo,
            "next_release_at": next_release_at,
            "latest_release_at": latest_release_at,
            "clearing_period_hours": int(
                REP_PROCEEDS_CLEARING_PERIOD.total_seconds() // 3600
            ),
        }
