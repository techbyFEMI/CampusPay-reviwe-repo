from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.models.enums import approles, provisioningstat
from app.models.provisioning import AccountProvisioning
from app.services.auth.account_provisioning_service import AccountProvisioningService
from app.services.auth.reconciliation_service import ProvisioningReconciliationService
from app.services.supabase_auth import SupabaseAuthError


def make_service():
    session = AsyncMock()
    provisioning_repository = MagicMock()
    roster_repository = MagicMock()
    user_repository = MagicMock()
    wallet_repository = MagicMock()
    service = AccountProvisioningService(
        session,
        provisioning_repository,
        roster_repository,
        user_repository,
        wallet_repository,
    )
    return service


def make_reconciliation_service():
    provisioning_service = make_service()
    service = ProvisioningReconciliationService(
        provisioning_service,
    )
    return service


@pytest.mark.asyncio
async def test_provisioning_retry_rejects_changed_details():
    service = make_service()
    record = MagicMock(
        full_name="Ada Student",
        email="ada@example.edu",
        phone="+2348012345678",
        dva_consent=True,
        role=approles.Student,
        department_id="department-1",
        status=provisioningstat.pending,
    )

    with pytest.raises(ValueError, match="same account details"):
        await service._validate_provisioning_request(
            record,
            "Ada Student",
            "changed@example.edu",
            "+2348012345678",
            True,
            approles.Student,
            "department-1",
        )


@pytest.mark.asyncio
async def test_provisioning_marked_for_cleanup_requires_manual_review():
    service = make_service()
    record = MagicMock(
        full_name="Ada Student",
        email="ada@example.edu",
        phone=None,
        dva_consent=True,
        role=approles.Student,
        department_id="department-1",
        status=provisioningstat.cleanup_required,
    )

    with pytest.raises(ValueError, match="support review"):
        await service._validate_provisioning_request(
            record,
            "Ada Student",
            "ada@example.edu",
            None,
            True,
            approles.Student,
            "department-1",
        )


@pytest.mark.asyncio
async def test_claim_recovery_reuses_auth_user_tagged_with_provisioning_id(monkeypatch):
    service = make_service()
    record = MagicMock(
        provisioning_id="provisioning-1",
        email="ada@example.edu",
        matric_number="DS123456",
    )
    monkeypatch.setattr(
        "app.services.auth.account_provisioning_service.create_auth_user",
        AsyncMock(side_effect=SupabaseAuthError("identity may already exist")),
    )
    monkeypatch.setattr(
        "app.services.auth.account_provisioning_service.find_auth_user_by_provisioning_id",
        AsyncMock(
            return_value={
                "id": "auth-user-1",
                "email": "ada@example.edu",
                "user_metadata": {
                    "matric_number": "DS123456",
                    "campuspay_provisioning_id": "provisioning-1",
                },
            }
        ),
    )

    auth_user_id = await service._create_or_recover_auth_identity(record, "unused-password")

    assert auth_user_id == "auth-user-1"


@pytest.mark.asyncio
async def test_new_provisioning_stores_dva_consent_timestamp_and_version():
    service = make_service()
    service.provisioning_repository.get_by_matric = AsyncMock(return_value=None)
    service.user_repository.get_user_by_matric_number = AsyncMock(return_value=None)
    service.user_repository.get_user_by_email = AsyncMock(return_value=None)
    service.user_repository.get_user_by_phone = AsyncMock(return_value=None)
    department = MagicMock(department_id="department-1")

    await service._create_provisioning_reservation(
        "DS123456",
        "Sanusi Ibrahim",
        "sanusi@example.edu",
        "+2348012345678",
        True,
        approles.Student,
        department,
    )

    saved_record = service.provisioning_repository.add.call_args.args[0]
    assert saved_record.dva_consent is True
    assert saved_record.dva_consent_at is not None
    assert saved_record.dva_consent_version == "dva-v1"


def test_provisioning_record_never_contains_password_field():
    assert not hasattr(AccountProvisioning, "password")


@pytest.mark.asyncio
async def test_orphan_cleanup_only_deletes_old_tagged_unmatched_auth_users(monkeypatch):
    delete = AsyncMock()
    service = make_reconciliation_service()
    service.provisioning_repository.get_by_id = AsyncMock(return_value=None)
    service.user_repository.get_user_by_id_readonly = AsyncMock(return_value=None)
    monkeypatch.setattr("app.services.auth.reconciliation_service.delete_auth_user", delete)
    now = datetime.now(timezone.utc)
    tagged_users = {
        "old-provisioning-id": {
            "id": "old-auth-id",
            "created_at": (now - timedelta(hours=25)).isoformat(),
        },
        "recent-provisioning-id": {
            "id": "recent-auth-id",
            "created_at": (now - timedelta(hours=2)).isoformat(),
        },
    }

    deleted = await service._delete_old_orphans(tagged_users, orphan_grace_hours=24)

    assert deleted == 1
    delete.assert_awaited_once_with("old-auth-id")


@pytest.mark.asyncio
async def test_orphan_cleanup_keeps_auth_users_with_local_profile(monkeypatch):
    service = make_reconciliation_service()
    service.provisioning_repository.get_by_id = AsyncMock(return_value=None)
    service.user_repository.get_user_by_id_readonly = AsyncMock(
        return_value="local-user-id"
    )
    delete = AsyncMock()
    monkeypatch.setattr("app.services.auth.reconciliation_service.delete_auth_user", delete)
    tagged_users = {
        "provisioning-id": {
            "id": "auth-id",
            "created_at": (datetime.now(timezone.utc) - timedelta(days=2)).isoformat(),
        }
    }

    deleted = await service._delete_old_orphans(tagged_users, orphan_grace_hours=24)

    assert deleted == 0
    delete.assert_not_awaited()
