from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import approles
from app.models.feature_flags import FeatureFlag, FeatureFlagAudit
from app.repositories.feature_flags import FeatureFlagRepository
from app.repositories.user import UserRepository
from app.schemas.feature_flags import CashbackFlagAuditItem, CashbackFlagResponse
from app.services.errors import AccessDeniedError, UserNotFoundError


CASHBACK_FLAG_KEY = "cashback"


class FeatureFlagService:
    def __init__(
        self,
        session: AsyncSession,
        flag_repository: FeatureFlagRepository,
        user_repository: UserRepository,
    ):
        self.session = session
        self.flag_repository = flag_repository
        self.user_repository = user_repository

    async def is_cashback_enabled(self) -> tuple[bool, int]:
        """Read the runtime flag; a missing seeded row safely means disabled."""
        flag = await self.flag_repository.get(CASHBACK_FLAG_KEY)
        if flag is None:
            return False, 0
        return flag.enabled, flag.version

    async def get_cashback_flag(self, actor_user_id: str) -> CashbackFlagResponse:
        await self._require_admin(actor_user_id)
        flag = await self.flag_repository.get(CASHBACK_FLAG_KEY)
        if flag is None:
            return CashbackFlagResponse(enabled=False, version=0)
        return CashbackFlagResponse(
            enabled=flag.enabled,
            version=flag.version,
            updated_by=flag.updated_by,
            updated_at=flag.updated_at,
        )

    async def set_cashback_flag(
        self, actor_user_id: str, enabled: bool, reason: str
    ) -> CashbackFlagResponse:
        await self._require_admin(actor_user_id)

        flag = await self.flag_repository.get(CASHBACK_FLAG_KEY, for_update=True)
        flag_was_created = flag is None
        if flag is None:
            flag = FeatureFlag(
                flag_key=CASHBACK_FLAG_KEY,
                enabled=False,
                version=1,
            )
            self.flag_repository.add(flag)
            await self.session.flush()

        if flag.enabled == enabled:
            if flag_was_created:
                flag.updated_by = actor_user_id
                await self.session.commit()
            return self._cashback_flag_response(flag)

        previous_enabled = flag.enabled
        flag.enabled = enabled
        flag.version += 1
        flag.updated_by = actor_user_id
        flag.updated_at = datetime.now(timezone.utc)
        self.flag_repository.add_audit(
            FeatureFlagAudit(
                flag_key=CASHBACK_FLAG_KEY,
                previous_enabled=previous_enabled,
                enabled=enabled,
                version=flag.version,
                changed_by=actor_user_id,
                reason=reason.strip(),
                changed_at=flag.updated_at,
            )
        )
        await self.session.commit()
        return self._cashback_flag_response(flag)

    async def list_cashback_audit(
        self, actor_user_id: str, limit: int = 50, offset: int = 0
    ) -> list[CashbackFlagAuditItem]:
        await self._require_admin(actor_user_id)
        rows = await self.flag_repository.list_audits(
            CASHBACK_FLAG_KEY, limit=limit, offset=offset
        )
        return [
            CashbackFlagAuditItem(
                audit_id=row.audit_id,
                flag_key=row.flag_key,
                previous_enabled=row.previous_enabled,
                enabled=row.enabled,
                version=row.version,
                changed_by=row.changed_by,
                reason=row.reason,
                changed_at=row.changed_at,
            )
            for row in rows
        ]

    async def _require_admin(self, actor_user_id: str) -> None:
        actor = await self.user_repository.get_user_by_id(actor_user_id)
        if actor is None:
            raise UserNotFoundError("Admin profile not found")
        if actor.role != approles.Admin:
            raise AccessDeniedError("Admin access required")

    @staticmethod
    def _cashback_flag_response(flag: FeatureFlag) -> CashbackFlagResponse:
        return CashbackFlagResponse(
            enabled=flag.enabled,
            version=flag.version,
            updated_by=flag.updated_by,
            updated_at=flag.updated_at,
        )
