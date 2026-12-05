"""Recovery and cleanup for interrupted account provisioning."""

import logging
from datetime import datetime, timedelta, timezone

from app.models.enums import approles, provisioningstat
from app.models.provisioning import AccountProvisioning
from app.services.auth.account_provisioning_service import AccountProvisioningService
from app.services.supabase_auth import (
    SupabaseAuthError,
    delete_auth_user,
    list_auth_users,
)

logger = logging.getLogger(__name__)

class ProvisioningReconciliationService:
    def __init__(self, account_provisioning_service: AccountProvisioningService):
        self.account_provisioning_service = account_provisioning_service
        self.session = account_provisioning_service.session
        self.provisioning_repository = (
            account_provisioning_service.provisioning_repository
        )
        self.user_repository = account_provisioning_service.user_repository

    async def reconcile_provisioning(self, *, orphan_grace_hours: int = 24) -> dict:
        auth_users = await self._list_all_auth_users()
        by_id = {user.get("id"): user for user in auth_users}
        by_provisioning = self._index_auth_users_by_provisioning(auth_users)
        records = await self.provisioning_repository.list_incomplete()
        report = self._empty_reconciliation_report(len(records))
        report.update(await self._reconcile_records(records, by_id, by_provisioning))
        report["orphaned_supabase_users_deleted"] = await self._delete_old_orphans(
            by_provisioning, orphan_grace_hours
        )
        return report

    @staticmethod
    def _empty_reconciliation_report(examined: int) -> dict[str, int]:
        return {
            "examined": examined,
            "completed": 0,
            "awaiting_supabase_user": 0,
            "orphaned_supabase_users_deleted": 0,
            "manual_review": 0,
            "failed": 0,
        }

    @staticmethod
    def _index_auth_users_by_provisioning(auth_users: list[dict]) -> dict[str, dict]:
        return {
            metadata["campuspay_provisioning_id"]: user
            for user in auth_users
            if (metadata := user.get("user_metadata") or {}).get(
                "campuspay_provisioning_id"
            )
        }

    async def _reconcile_records(
        self, records: list[AccountProvisioning], by_id: dict, by_provisioning: dict
    ) -> dict[str, int]:
        outcomes = {
            "completed": 0,
            "awaiting_supabase_user": 0,
            "manual_review": 0,
            "failed": 0,
        }
        for record in records:
            outcome = await self._reconcile_record(record, by_id, by_provisioning)
            outcomes[outcome] += 1
        return outcomes

    async def _reconcile_record(
        self, record: AccountProvisioning, by_id: dict, by_provisioning: dict
    ) -> str:
        if record.status == provisioningstat.cleanup_required:
            return "manual_review"
        auth_user = self._match_auth_user(record, by_id, by_provisioning)
        if auth_user is None:
            return "awaiting_supabase_user"
        try:
            await self._restore_profile_from_auth_user(record, auth_user)
            return "completed"
        except ValueError:
            await self.session.rollback()
            await self._mark_provisioning_for_review(
                record.provisioning_id, "auth_identity_or_profile_mismatch"
            )
            return "manual_review"
        except Exception:
            await self.session.rollback()
            logger.exception(
                "provisioning_reconciliation_failed",
                extra={"provisioning_id": record.provisioning_id},
            )
            await self.account_provisioning_service.record_provisioning_error(
                record.provisioning_id, "profile_recovery_failed"
            )
            return "failed"

    @staticmethod
    def _match_auth_user(
        record: AccountProvisioning, by_id: dict, by_provisioning: dict
    ) -> dict | None:
        if record.auth_user_id and record.auth_user_id in by_id:
            return by_id[record.auth_user_id]
        return by_provisioning.get(record.provisioning_id)

    async def _restore_profile_from_auth_user(
        self, record: AccountProvisioning, auth_user: dict
    ) -> None:
        self.account_provisioning_service.validate_auth_identity(record, auth_user)
        if record.auth_user_id and record.auth_user_id != auth_user["id"]:
            raise ValueError("Provisioning record points to another Auth user.")
        record.auth_user_id = auth_user["id"]
        record.status = provisioningstat.auth_user_created
        record.last_error = None
        await self.session.commit()
        current = await self.provisioning_repository.get_by_id(
            record.provisioning_id, for_update=True
        )
        if current is None:
            raise RuntimeError("Provisioning record disappeared during recovery.")
        await self.account_provisioning_service.complete_profile(current)

    async def _list_all_auth_users(self) -> list[dict]:
        page = 1
        page_size = 1000
        result: list[dict] = []
        while True:
            users_page = await list_auth_users(page=page, per_page=page_size)
            result.extend(users_page)
            if len(users_page) < page_size:
                return result
            page += 1

    async def _delete_old_orphans(
        self, by_provisioning: dict, orphan_grace_hours: int
    ) -> int:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=orphan_grace_hours)
        deleted = 0
        for provisioning_id, auth_user in by_provisioning.items():
            if await self.provisioning_repository.get_by_id(provisioning_id):
                continue
            if await self.user_repository.get_user_by_id_readonly(auth_user["id"]):
                continue
            created_at = self._parse_auth_created_at(auth_user.get("created_at"))
            if created_at is None or created_at > cutoff:
                continue
            try:
                await delete_auth_user(auth_user["id"])
                deleted += 1
            except SupabaseAuthError:
                logger.exception(
                    "orphaned_supabase_user_cleanup_failed",
                    extra={"auth_user_id": auth_user.get("id")},
                )
        return deleted

    @staticmethod
    def _parse_auth_created_at(value: str | None) -> datetime | None:
        if not value:
            return None
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)

    async def _mark_provisioning_for_review(
        self, provisioning_id: str, error_code: str
    ) -> None:
        record = await self.provisioning_repository.get_by_id(
            provisioning_id, for_update=True
        )
        if record is None or record.status == provisioningstat.completed:
            return
        record.status = provisioningstat.cleanup_required
        record.last_error = error_code
        await self.session.commit()
