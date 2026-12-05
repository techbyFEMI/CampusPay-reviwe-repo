"""Database operations for atomically posting ledger journals."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import accounttype
from app.models.ledger import Journal, JournalEntry, LedgerAccount


class LedgerRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_journal_by_reference(self, reference: str) -> Journal | None:
        result = await self.session.execute(
            select(Journal).where(Journal.reference == reference)
        )
        return result.scalar_one_or_none()

    async def get_accounts_for_update(
        self, account_ids: set[str]
    ) -> dict[str, LedgerAccount]:
        result = await self.session.execute(
            select(LedgerAccount)
            .where(LedgerAccount.account_id.in_(account_ids))
            .order_by(LedgerAccount.account_id)
            .with_for_update()
        )
        return {account.account_id: account for account in result.scalars().all()}

    async def get_user_account(
        self,
        account_type: accounttype,
        user_id: str,
        currency: str = "NGN",
        *,
        for_update: bool = False,
    ) -> LedgerAccount | None:
        statement = select(LedgerAccount).where(
            LedgerAccount.account_type == account_type,
            LedgerAccount.user_id == user_id,
            LedgerAccount.currency == currency,
        )
        if for_update:
            statement = statement.with_for_update()
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def get_system_account(
        self,
        account_type: accounttype,
        currency: str = "NGN",
        *,
        for_update: bool = False,
    ) -> LedgerAccount | None:
        statement = select(LedgerAccount).where(
            LedgerAccount.account_type == account_type,
            LedgerAccount.user_id.is_(None),
            LedgerAccount.currency == currency,
        )
        if for_update:
            statement = statement.with_for_update()
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    def add_account(self, account: LedgerAccount) -> None:
        self.session.add(account)

    def add_journal(
        self, journal: Journal, entries: list[JournalEntry]
    ) -> None:
        self.session.add(journal)
        self.session.add_all(entries)

    async def flush(self) -> None:
        """Send writes to the database without committing the caller's transaction."""
        await self.session.flush()
