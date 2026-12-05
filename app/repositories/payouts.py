"""Database operations for rep payout requests."""

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import payoutstatus
from app.models.payout import RepPayout


class PayoutRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    def add(self, payout: RepPayout) -> None:
        self.session.add(payout)

    async def get_by_reference_for_update(self, reference: str) -> RepPayout | None:
        result = await self.session.execute(
            select(RepPayout)
            .where(RepPayout.provider_reference == reference)
            .with_for_update()
        )
        return result.scalar_one_or_none()

    async def get_by_id_for_update(self, payout_id: str) -> RepPayout | None:
        result = await self.session.execute(
            select(RepPayout)
            .where(RepPayout.payout_id == payout_id)
            .with_for_update()
        )
        return result.scalar_one_or_none()

    async def claim_provider_dispatch(self, payout_id: str) -> RepPayout | None:
        """Atomically claim the first provider initiation for a reserved payout.

        An ambiguous provider outcome is deliberately not claimable again here:
        it must be resolved by reconciliation before any retry can be safe.
        """
        result = await self.session.execute(
            update(RepPayout)
            .where(
                RepPayout.payout_id == payout_id,
                RepPayout.status == payoutstatus.reserved,
                RepPayout.provider_dispatch_state == "ready",
            )
            .values(
                provider_dispatch_state="in_progress",
                updated_at=func.now(),
            )
            .returning(RepPayout.payout_id)
        )
        claimed_id = result.scalar_one_or_none()
        await self.session.commit()
        if claimed_id is None:
            return None
        return await self.get_by_id(claimed_id)

    async def get_by_id(self, payout_id: str) -> RepPayout | None:
        result = await self.session.execute(
            select(RepPayout).where(RepPayout.payout_id == payout_id)
        )
        return result.scalar_one_or_none()

    async def get_for_rep(self, payout_id: str, rep_id: str) -> RepPayout | None:
        result = await self.session.execute(
            select(RepPayout).where(
                RepPayout.payout_id == payout_id,
                RepPayout.rep_id == rep_id,
            )
        )
        return result.scalar_one_or_none()

    async def list_fee_reconciliation_candidates(self, *, limit: int = 10) -> list[str]:
        """Return successful-transfer fee mismatches for durable background checks."""
        result = await self.session.execute(
            select(RepPayout.payout_id)
            .where(
                or_(
                    and_(
                        RepPayout.failure_reason == "provider_fee_pending",
                        RepPayout.status.in_(
                            (payoutstatus.review_required, payoutstatus.succeeded)
                        ),
                    ),
                    and_(
                        RepPayout.failure_reason
                        == "provider_amount_or_transfer_fee_mismatch_or_missing",
                        RepPayout.status == payoutstatus.review_required,
                    ),
                ),
            )
            .order_by(RepPayout.created_at.asc())
            .limit(limit)
        )
        return list(result.scalars().all())
