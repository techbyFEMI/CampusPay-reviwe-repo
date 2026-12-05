"""Persistence operations for Paystack DVA records."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.identity import accounts, users


class AccountRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_by_owner(self, owner_user_id: str, *, for_update: bool = False):
        statement = select(accounts).where(accounts.owner_user_id == owner_user_id)
        if for_update:
            statement = statement.with_for_update()
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def get_by_customer_code(self, customer_code: str, *, for_update: bool = False):
        statement = select(accounts).where(
            accounts.provider_customer_code == customer_code
        )
        if for_update:
            statement = statement.with_for_update()
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def get_by_provider_dva_id(
        self, provider_dva_id: str, *, for_update: bool = False
    ):
        statement = select(accounts).where(accounts.provider_dva_id == provider_dva_id)
        if for_update:
            statement = statement.with_for_update()
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def get_by_email(self, email: str, *, for_update: bool = False):
        statement = (
            select(accounts)
            .join(users, users.user_id == accounts.owner_user_id)
            .where(users.email == email)
        )
        if for_update:
            statement = statement.with_for_update(of=accounts)
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    def add(self, account: accounts) -> None:
        self.session.add(account)
