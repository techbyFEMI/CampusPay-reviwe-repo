"""Persistence operations for durable account provisioning records."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import provisioningstat
from app.models.provisioning import AccountProvisioning


class ProvisioningRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_by_matric(
        self, matric_number: str, *, for_update: bool = False
    ) -> AccountProvisioning | None:
        statement = select(AccountProvisioning).where(
            AccountProvisioning.matric_number == matric_number
        )
        if for_update:
            statement = statement.with_for_update()
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def get_by_id(
        self, provisioning_id: str, *, for_update: bool = False
    ) -> AccountProvisioning | None:
        statement = select(AccountProvisioning).where(
            AccountProvisioning.provisioning_id == provisioning_id
        )
        if for_update:
            statement = statement.with_for_update()
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def get_by_email(self, email: str) -> AccountProvisioning | None:
        result = await self.session.execute(
            select(AccountProvisioning).where(AccountProvisioning.email == email)
        )
        return result.scalar_one_or_none()

    async def list_incomplete(self) -> list[AccountProvisioning]:
        result = await self.session.execute(
            select(AccountProvisioning)
            .where(AccountProvisioning.status != provisioningstat.completed)
            .order_by(AccountProvisioning.created_at)
        )
        return list(result.scalars().all())

    def add(self, record: AccountProvisioning) -> AccountProvisioning:
        self.session.add(record)
        return record
