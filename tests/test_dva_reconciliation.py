from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.models.enums import accstatus, dva_provisioning_status
from app.models.identity import accounts, users
from app.providers.paystack.dva import PaystackDVAClient
from app.services.dva_reconciliation_service import (
    DVAReconciliationError,
    DVAReconciliationService,
)


PROVIDER_DVA = {
    "id": 10356592,
    "account_name": "TEST-MANAGED-ACCOUNT",
    "account_number": "1238563580",
    "bank": {"name": "Test Bank", "id": 24, "slug": "test-bank"},
    "active": True,
    "assigned": True,
    "created_at": "2026-10-24T15:25:53.000Z",
    "customer": {
        "first_name": "Sanusi",
        "last_name": "Adetomiwa",
        "email": "techbyfemi@gmail.com",
        "customer_code": "CUS_nc96xxy2ymn6t2b",
        "phone": "+2348056971172",
        "international_format_phone": "+2348056971172",
        "domain": "test",
    },
}


def make_service(account=None, provider_data=None):
    session = AsyncMock()
    account_repository = MagicMock()
    account_repository.get_by_owner = AsyncMock(return_value=account)
    account_repository.get_by_customer_code = AsyncMock(return_value=None)
    account_repository.get_by_provider_dva_id = AsyncMock(return_value=None)
    user_repository = MagicMock()
    user_repository.get_user_by_id = AsyncMock(
        return_value=users(
            user_id="user-1",
            full_name="Sanusi Ibrahim Adetomiwa",
            email="techbyfemi@gmail.com",
            phone="+2348056971172",
        )
    )
    provider = MagicMock()
    provider.fetch = AsyncMock(return_value=provider_data or PROVIDER_DVA)
    service = DVAReconciliationService(
        session, account_repository, user_repository, provider
    )
    return service, session, account_repository, user_repository, provider


def make_account(**overrides):
    values = {
        "owner_user_id": "user-1",
        "account_reference": "campuspay-dva:user-1",
        "status": accstatus.active,
        "dva_status": dva_provisioning_status.pending,
    }
    values.update(overrides)
    return accounts(**values)


@pytest.mark.asyncio
async def test_reconciles_existing_active_assigned_dva_without_assigning_again(
    monkeypatch,
):
    monkeypatch.setattr(
        "app.services.dva_reconciliation_service.settings.PAYSTACK_SECRET_KEY",
        "sk_test_example",
    )
    account = make_account()
    service, session, _, _, provider = make_service(account)

    result = await service.reconcile(user_id="user-1", provider_dva_id=10356592)

    assert result == {
        "user_id": "user-1",
        "dva_status": "assigned",
        "bank_account_number": "1238563580",
        "bank_name": "Test Bank",
    }
    assert account.provider_customer_code == "CUS_nc96xxy2ymn6t2b"
    assert account.provider_dva_id == "10356592"
    assert account.dva_status == dva_provisioning_status.assigned
    assert account.provider_error is None
    assert account.assigned_at == datetime(2026, 10, 24, 15, 25, 53, tzinfo=timezone.utc)
    provider.fetch.assert_awaited_once_with(10356592)
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_reconciliation_is_idempotent_for_same_provider_account(monkeypatch):
    monkeypatch.setattr(
        "app.services.dva_reconciliation_service.settings.PAYSTACK_SECRET_KEY",
        "sk_test_example",
    )
    account = make_account(
        provider_customer_code="CUS_nc96xxy2ymn6t2b",
        provider_dva_id="10356592",
        bank_account_number="1238563580",
        bank_name="Test Bank",
        dva_status=dva_provisioning_status.assigned,
    )
    service, _, _, _, _ = make_service(account)

    result = await service.reconcile(user_id="user-1", provider_dva_id=10356592)

    assert result["dva_status"] == "assigned"


@pytest.mark.asyncio
async def test_reconciliation_rejects_mismatched_customer_before_database_write(
    monkeypatch,
):
    monkeypatch.setattr(
        "app.services.dva_reconciliation_service.settings.PAYSTACK_SECRET_KEY",
        "sk_test_example",
    )
    account = make_account()
    data = {**PROVIDER_DVA, "customer": {**PROVIDER_DVA["customer"], "email": "other@example.com"}}
    service, session, _, _, _ = make_service(account, data)

    with pytest.raises(DVAReconciliationError, match="email does not match"):
        await service.reconcile(user_id="user-1", provider_dva_id=10356592)

    session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_reconciliation_rejects_live_test_domain_mismatch(monkeypatch):
    monkeypatch.setattr(
        "app.services.dva_reconciliation_service.settings.PAYSTACK_SECRET_KEY",
        "sk_live_example",
    )
    service, session, _, _, _ = make_service(make_account())

    with pytest.raises(DVAReconciliationError, match="environment does not match"):
        await service.reconcile(user_id="user-1", provider_dva_id=10356592)

    session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_dva_provider_fetch_uses_get_without_mutating_provider_state(monkeypatch):
    import httpx

    monkeypatch.setattr("app.providers.paystack.dva.settings.PAYSTACK_SECRET_KEY", "sk_test_example")
    real_client = httpx.AsyncClient

    def handler(request):
        assert request.method == "GET"
        assert request.url.path == "/dedicated_account/10356592"
        assert request.headers["Authorization"] == "Bearer sk_test_example"
        return httpx.Response(200, json={"status": True, "data": PROVIDER_DVA})

    transport = httpx.MockTransport(handler)

    class MockClientContext:
        def __init__(self, timeout):
            self.client = real_client(transport=transport, timeout=timeout)

        async def __aenter__(self):
            return await self.client.__aenter__()

        async def __aexit__(self, *args):
            return await self.client.__aexit__(*args)

    monkeypatch.setattr("app.providers.paystack.dva.httpx.AsyncClient", MockClientContext)

    result = await PaystackDVAClient().fetch(10356592)

    assert result["id"] == 10356592
    assert result["assigned"] is True
