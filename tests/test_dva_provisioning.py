from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.models.enums import accstatus, approles, dva_provisioning_status
from app.models.identity import accounts, users
from app.models.provisioning import AccountProvisioning
from app.services.dva_provisioning_service import DVAProvisioningService
from app.providers.paystack.dva import PaystackDVAOutcomeUnknownError
from app.services.webhook_service import PaystackWebhookService


def make_provisioning_service(existing=None, provider=None):
    session = AsyncMock()
    repository = MagicMock()
    repository.get_by_owner = AsyncMock(return_value=existing)
    def add_account(account):
        repository.added = account
        repository.get_by_owner.return_value = account

    repository.add.side_effect = add_account
    if provider is None:
        provider = MagicMock()
        provider.assign = AsyncMock()
    service = DVAProvisioningService(session, repository, provider)
    user = users(
        user_id="user-1",
        role=approles.Student,
        full_name="Sanusi Ibrahim",
        email="sanusi@example.edu",
        phone="+2348012345678",
    )
    provisioning = AccountProvisioning(
        provisioning_id="provisioning-1",
        matric_number="DS123456",
        department_id="department-1",
        role="Student",
        full_name=user.full_name,
        email=user.email,
        phone=user.phone,
        dva_consent=True,
        dva_consent_at=datetime.now(timezone.utc),
        dva_consent_version="dva-v1",
    )
    return service, user, provisioning, session, repository, provider


@pytest.mark.asyncio
async def test_first_dva_request_is_queued_without_waiting_for_provider(monkeypatch):
    monkeypatch.setattr("app.services.dva_provisioning_service.settings.PAYSTACK_DVA_PREFERRED_BANK", "test-bank")
    service, user, provisioning, session, repository, provider = make_provisioning_service()

    account = await service.ensure_for_user(user, provisioning)

    assert repository.add.call_count == 1
    assert account.dva_status == dva_provisioning_status.pending
    assert account.provider_error == "assignment_queued"
    assert account.bank_account_number is None
    session.commit.assert_awaited_once()
    provider.assign.assert_not_awaited()

    monkeypatch.setattr("app.services.dva_provisioning_service.settings.PAYSTACK_SECRET_KEY", "sk_test_fake")
    processed = await service.process_queued_assignment(user)

    assert processed is True
    assert account.provider_error is None
    assert session.commit.await_count == 3
    provider.assign.assert_awaited_once_with(
        {
            "email": "sanusi@example.edu",
            "first_name": "Sanusi",
            "last_name": "Ibrahim",
            "phone": "+2348012345678",
            "preferred_bank": "test-bank",
            "country": "NG",
        }
    )
    assert await service.process_queued_assignment(user) is False
    provider.assign.assert_awaited_once()


@pytest.mark.asyncio
async def test_existing_pending_dva_is_not_submitted_again(monkeypatch):
    monkeypatch.setattr("app.services.dva_provisioning_service.settings.PAYSTACK_DVA_PREFERRED_BANK", "test-bank")
    existing = accounts(
        owner_user_id="user-1",
        account_reference="campuspay-dva:user-1",
        status=accstatus.active,
        dva_status=dva_provisioning_status.pending,
    )
    service, user, provisioning, session, repository, provider = make_provisioning_service(existing)

    result = await service.ensure_for_user(user, provisioning)

    assert result is existing
    provider.assign.assert_not_awaited()
    session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_ambiguous_provider_result_requires_review_and_is_not_retried(monkeypatch):
    monkeypatch.setattr("app.services.dva_provisioning_service.settings.PAYSTACK_DVA_PREFERRED_BANK", "test-bank")
    provider = MagicMock()
    provider.assign = AsyncMock(side_effect=PaystackDVAOutcomeUnknownError("provider_outcome_unknown"))
    service, user, provisioning, session, repository, provider = make_provisioning_service(provider=provider)

    first = await service.ensure_for_user(user, provisioning)
    await service.process_queued_assignment(user)
    second = await service.ensure_for_user(user, provisioning)

    assert first.dva_status == dva_provisioning_status.review_required
    assert first.provider_error == "provider_outcome_unknown"
    assert second is first
    provider.assign.assert_awaited_once()


@pytest.mark.asyncio
async def test_missing_bank_configuration_can_be_retried_after_configuration(monkeypatch):
    monkeypatch.setattr(
        "app.services.dva_provisioning_service.settings.PAYSTACK_DVA_PREFERRED_BANK",
        None,
    )
    monkeypatch.setattr(
        "app.services.dva_provisioning_service.settings.PAYSTACK_SECRET_KEY",
        "test-secret",
    )
    existing = accounts(
        owner_user_id="user-1",
        account_reference="campuspay-dva:user-1",
        status=accstatus.active,
        dva_status=dva_provisioning_status.review_required,
        provider_error="preferred_bank_not_configured",
    )
    service, user, provisioning, _, _, provider = make_provisioning_service(existing)

    await service.ensure_for_user(user, provisioning)
    await service.process_queued_assignment(user)
    provider.assign.assert_not_awaited()

    monkeypatch.setattr(
        "app.services.dva_provisioning_service.settings.PAYSTACK_DVA_PREFERRED_BANK",
        "test-bank",
    )
    await service.ensure_for_user(user, provisioning)
    await service.process_queued_assignment(user)

    provider.assign.assert_awaited_once()
    assert existing.dva_status == dva_provisioning_status.pending


@pytest.mark.asyncio
async def test_dva_assignment_webhook_saves_provider_account_details():
    session = AsyncMock()
    session.add = MagicMock()
    repository = MagicMock()
    service = PaystackWebhookService(session, repository)
    account = accounts(
        owner_user_id="user-1",
        account_reference="campuspay-dva:user-1",
        status=accstatus.active,
        dva_status=dva_provisioning_status.pending,
    )
    service._get_dva_assignment_account = AsyncMock(return_value=account)

    await service._process_dva_assignment_success(
        {
            "customer": {
                "customer_code": "CUS_test123",
                "email": "sanusi@example.edu",
            },
            "dedicated_account": {
                "id": 321,
                "account_number": "0123456789",
                "bank": {"name": "Test Bank"},
            },
        }
    )

    assert account.provider_customer_code == "CUS_test123"
    assert account.provider_dva_id == "321"
    assert account.bank_account_number == "0123456789"
    assert account.bank_name == "Test Bank"
    assert account.dva_status == dva_provisioning_status.assigned
    assert account.assigned_at is not None
