from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import accounttype
from app.models.identity import accounts, users
from app.models.ledger import Journal, JournalEntry, LedgerAccount
from app.models.orders import orders
from app.models.wallet import wallets


class WalletRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    def add_wallet(self, user_id: str) -> wallets:
        wallet = wallets(user_id=user_id, balance_kobo=0, currency="NGN")
        self.session.add(wallet)
        return wallet

    async def get_wallet_exists(self, user_id: str) -> bool:
        result = await self.session.execute(
            select(exists().where(wallets.user_id == user_id))
        )
        return bool(result.scalar_one())

    async def get_wallet_for_update(self, user_id: str):
        result = await self.session.execute(
            select(wallets).where(wallets.user_id == user_id).with_for_update()
        )
        return result.scalar_one_or_none()

    async def get_wallet_snapshot(self, user_id: str):
        statement = (
            select(users, wallets, accounts)
            .join(wallets, wallets.user_id == users.user_id)
            .outerjoin(accounts, accounts.owner_user_id == users.user_id)
            .where(users.user_id == user_id)
        )
        result = await self.session.execute(statement)
        return result.first()

    async def get_ledger_balance(
        self, account_type: accounttype, user_id: str
    ) -> int | None:
        result = await self.session.execute(
            select(LedgerAccount.balance_kobo).where(
                LedgerAccount.account_type == account_type,
                LedgerAccount.user_id == user_id,
                LedgerAccount.currency == "NGN",
            )
        )
        return result.scalar_one_or_none()

    async def list_transactions(self, user_id: str, limit: int, offset: int):
        # Rep payouts move through an internal in-progress ledger account. Only
        # show changes to the rep's spendable balance; exposing both ledger sides
        # makes each reserve/release appear twice in the transaction history.
        account_ids = select(LedgerAccount.account_id).where(
            LedgerAccount.user_id == user_id,
            LedgerAccount.account_type.in_(
                (accounttype.student_wallet, accounttype.rep_available)
            ),
        )
        statement = (
            select(
                JournalEntry,
                Journal,
                orders.item_description,
                users.full_name,
            )
            .join(Journal, Journal.journal_id == JournalEntry.journal_id)
            .outerjoin(
                orders,
                Journal.reference == ("order:" + orders.order_id + ":payment"),
            )
            .outerjoin(users, users.user_id == orders.student_id)
            .where(JournalEntry.account_id.in_(account_ids))
            .order_by(Journal.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        result = await self.session.execute(statement)
        return result.all()
