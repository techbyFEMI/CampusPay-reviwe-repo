from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import accounttype
from app.models.ledger import LedgerAccount
from app.models.payout import RepPayout
from app.models.wallet import wallets
from app.models.webhooks import webhook_events
from app.models.identity import accounts, users


class WebhookRepository:
    """Persistence operations used by payment provider webhook workflows."""

    def __init__(self, session: AsyncSession):
        self.session = session

    def add_event(self, event: webhook_events) -> None:
        self.session.add(event)

    async def get_dva_by_customer_code(
        self, customer_code: str, *, for_update: bool = False
    ):
        statement = select(accounts).where(
            accounts.provider_customer_code == customer_code
        )
        if for_update:
            statement = statement.with_for_update()
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def get_dva_by_email_for_update(self, email: str):
        result = await self.session.execute(
            select(accounts)
            .join(users, users.user_id == accounts.owner_user_id)
            .where(users.email == email)
            .with_for_update(of=accounts)
        )
        return result.scalar_one_or_none()

    async def get_wallet_for_update(self, user_id: str):
        result = await self.session.execute(
            select(wallets).where(wallets.user_id == user_id).with_for_update()
        )
        return result.scalar_one_or_none()

    async def get_ledger_account(
        self,
        *,
        account_type: accounttype,
        user_id: str | None,
        currency: str,
        for_update: bool = False,
    ):
        statement = select(LedgerAccount).where(
            LedgerAccount.account_type == account_type,
            LedgerAccount.currency == currency,
        )
        statement = statement.where(
            LedgerAccount.user_id.is_(None)
            if user_id is None
            else LedgerAccount.user_id == user_id
        )
        if for_update:
            statement = statement.with_for_update()
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    def add_ledger_account(self, account: LedgerAccount) -> None:
        self.session.add(account)

    def add_journal(self, journal) -> None:
        self.session.add(journal)

    def add_journal_entries(self, entries: list) -> None:
        self.session.add_all(entries)

    async def get_rep_payout_for_update(self, reference: str | None):
        if not reference:
            return None
        result = await self.session.execute(
            select(RepPayout)
            .where(RepPayout.provider_reference == reference)
            .with_for_update()
        )
        return result.scalar_one_or_none()

    async def commit(self) -> None:
        await self.session.commit()

    async def rollback(self) -> None:
        await self.session.rollback()
