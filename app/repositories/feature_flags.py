from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.feature_flags import FeatureFlag, FeatureFlagAudit


class FeatureFlagRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get(self, flag_key: str, *, for_update: bool = False) -> FeatureFlag | None:
        statement = select(FeatureFlag).where(FeatureFlag.flag_key == flag_key)
        if for_update:
            statement = statement.with_for_update()
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def get_enabled(self, flag_key: str) -> tuple[bool, int]:
        """Return a fail-closed setting snapshot; missing rows mean disabled."""
        flag = await self.get(flag_key)
        if flag is None:
            return False, 0
        return flag.enabled, flag.version

    def add(self, flag: FeatureFlag) -> None:
        self.session.add(flag)

    def add_audit(self, audit: FeatureFlagAudit) -> None:
        self.session.add(audit)

    async def list_audits(self, flag_key: str, limit: int, offset: int):
        result = await self.session.execute(
            select(FeatureFlagAudit)
            .where(FeatureFlagAudit.flag_key == flag_key)
            .order_by(
                FeatureFlagAudit.changed_at.desc(), FeatureFlagAudit.audit_id.desc()
            )
            .limit(limit)
            .offset(offset)
        )
        return result.scalars().all()
