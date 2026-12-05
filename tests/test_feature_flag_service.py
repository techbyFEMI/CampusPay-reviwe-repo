from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.models.enums import approles
from app.models.feature_flags import FeatureFlag
from app.repositories.feature_flags import FeatureFlagRepository
from app.services.errors import AccessDeniedError
from app.services.feature_flag_service import FeatureFlagService


def build_service(actor_role=approles.Admin, current_flag=None):
    session = AsyncMock()
    flag_repository = MagicMock(spec=FeatureFlagRepository)
    flag_repository.get = AsyncMock(return_value=current_flag)
    flag_repository.add = MagicMock()
    flag_repository.add_audit = MagicMock()
    flag_repository.list_audits = AsyncMock(return_value=[])
    user_repository = MagicMock()
    user_repository.get_user_by_id = AsyncMock(
        return_value=MagicMock(user_id="admin-1", role=actor_role)
    )
    return FeatureFlagService(session, flag_repository, user_repository), session, flag_repository


@pytest.mark.asyncio
async def test_missing_flag_fails_closed():
    service, _, _ = build_service(current_flag=None)

    assert await service.is_cashback_enabled() == (False, 0)
    status = await service.get_cashback_flag("admin-1")
    assert status.enabled is False
    assert status.version == 0


@pytest.mark.asyncio
async def test_only_admin_can_change_cashback_flag():
    service, _, repository = build_service(actor_role=approles.Rep)

    with pytest.raises(AccessDeniedError):
        await service.set_cashback_flag("rep-1", True, "Enable pilot cashback")

    repository.get.assert_not_awaited()
    repository.add_audit.assert_not_called()


@pytest.mark.asyncio
async def test_flag_change_is_versioned_audited_and_committed():
    flag = FeatureFlag(flag_key="cashback", enabled=False, version=1)
    service, session, repository = build_service(current_flag=flag)

    result = await service.set_cashback_flag(
        "admin-1", True, "Enable cashback for pilot launch"
    )

    assert result.enabled is True
    assert result.version == 2
    assert flag.updated_by == "admin-1"
    assert flag.updated_at.tzinfo == timezone.utc
    repository.add_audit.assert_called_once()
    audit = repository.add_audit.call_args.args[0]
    assert audit.previous_enabled is False
    assert audit.enabled is True
    assert audit.version == 2
    assert audit.changed_by == "admin-1"
    assert audit.reason == "Enable cashback for pilot launch"
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_setting_same_value_does_not_create_audit_or_increment_version():
    flag = FeatureFlag(
        flag_key="cashback",
        enabled=False,
        version=1,
        updated_at=datetime.now(timezone.utc),
    )
    service, session, repository = build_service(current_flag=flag)

    result = await service.set_cashback_flag("admin-1", False, "Already disabled")

    assert result.enabled is False
    assert result.version == 1
    repository.add_audit.assert_not_called()
    session.commit.assert_not_awaited()
