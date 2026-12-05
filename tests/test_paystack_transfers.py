import httpx
import pytest
from datetime import datetime, timezone

from app.providers.paystack.transfers import (
    PaystackTransferOutcomeUnknownError,
    PaystackTransferRejectedError,
    PaystackTransfersClient,
)


def install_mock_http(monkeypatch, handler):
    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)

    class MockClientContext:
        def __init__(self, timeout):
            self.client = real_client(transport=transport, timeout=timeout)

        async def __aenter__(self):
            return await self.client.__aenter__()

        async def __aexit__(self, *args):
            return await self.client.__aexit__(*args)

    monkeypatch.setattr(
        "app.providers.paystack.transfers.httpx.AsyncClient", MockClientContext
    )


@pytest.mark.asyncio
async def test_get_balance_returns_ngn_balance_in_kobo(monkeypatch):
    def handler(request):
        assert request.method == "GET"
        assert request.url.path == "/balance"
        return httpx.Response(
            200,
            json={
                "status": True,
                "data": [
                    {"currency": "USD", "balance": 900},
                    {"currency": "NGN", "balance": 50000},
                ],
            },
        )

    install_mock_http(monkeypatch, handler)
    result = await PaystackTransfersClient().get_balance()

    assert result == {"currency": "NGN", "balance_kobo": 50000}


@pytest.mark.asyncio
async def test_get_transfer_charges_matches_separate_fee_and_duty_rows(monkeypatch):
    monkeypatch.setattr(
        "app.providers.paystack.transfers.settings.PAYSTACK_SECRET_KEY",
        "sk_live_test-fixture",
    )
    monkeypatch.setattr(
        "app.providers.paystack.transfers.settings.APP_ENV", "production"
    )

    def handler(request):
        assert request.method == "GET"
        assert request.url.path == "/balance/ledger"
        assert request.url.params["page"] == "1"
        assert request.url.params["perPage"] == "100"
        assert request.url.params["from"].endswith("Z")
        return httpx.Response(
            200,
            json={
                "status": True,
                "data": [
                    {
                        "domain": "live",
                        "difference": -30000,
                        "reason": "CampusPay course representative payout",
                    },
                    {
                        "domain": "live",
                        "difference": -1000,
                        "reason": "Charge for transfer: TRF_ev6pvlx0571u1mir",
                    },
                    {
                        "domain": "live",
                        "difference": -5000,
                        "reason": "Stamp Duty for transfer: TRF_ev6pvlx0571u1mir",
                    },
                    {
                        "domain": "test",
                        "difference": -1000,
                        "reason": "Charge for transfer: TRF_ev6pvlx0571u1mir",
                    },
                ],
                "meta": {"pageCount": 1},
            },
        )

    install_mock_http(monkeypatch, handler)
    result = await PaystackTransfersClient().get_transfer_charges(
        transfer_code="TRF_ev6pvlx0571u1mir",
        from_datetime=datetime(2026, 11, 11, tzinfo=timezone.utc),
    )

    assert result.transfer_fee_kobo == 1000
    assert result.stamp_duty_kobo == 5000


@pytest.mark.asyncio
async def test_resolve_bank_account_returns_confirmed_name(monkeypatch):
    def handler(request):
        assert request.method == "GET"
        assert request.url.path == "/bank/resolve"
        assert request.url.params["account_number"] == "1234567890"
        assert request.url.params["bank_code"] == "044"
        return httpx.Response(
            200,
            json={
                "status": True,
                "data": {
                    "account_number": "1234567890",
                    "account_name": "Sanusi Ibrahim",
                    "bank_id": 1,
                },
            },
        )

    install_mock_http(monkeypatch, handler)
    result = await PaystackTransfersClient().resolve_bank_account(
        account_number="1234567890", bank_code="044"
    )

    assert result.account_name == "Sanusi Ibrahim"
    assert result.bank_id == 1


@pytest.mark.asyncio
async def test_create_recipient_keeps_only_account_last_four(monkeypatch):
    def handler(request):
        assert request.method == "POST"
        assert request.url.path == "/transferrecipient"
        assert request.read()
        return httpx.Response(
            200,
            json={
                "status": True,
                "data": {
                    "recipient_code": "RCP_test",
                    "name": "Sanusi Ibrahim",
                    "details": {
                        "account_number": "1234567890",
                        "account_name": None,
                        "bank_name": "Access Bank",
                    },
                },
            },
        )

    install_mock_http(monkeypatch, handler)
    result = await PaystackTransfersClient().create_recipient(
        name="Sanusi Ibrahim",
        account_number="1234567890",
        bank_code="044",
    )

    assert result.recipient_code == "RCP_test"
    assert result.account_name == "Sanusi Ibrahim"
    assert result.account_number_last4 == "7890"
    assert "1234567890" not in repr(result)


@pytest.mark.asyncio
async def test_initiate_transfer_preserves_pending_or_otp_status(monkeypatch):
    def handler(request):
        assert request.method == "POST"
        assert request.url.path == "/transfer"
        import json

        payload = json.loads(request.read())
        assert payload["source"] == "balance"
        assert payload["amount"] == 19990000
        assert payload["recipient"] == "RCP_test"
        assert payload["reference"] == "cp_payout_12345678901234567890"
        return httpx.Response(
            200,
            json={
                "status": True,
                "data": {
                    "reference": payload["reference"],
                    "amount": payload["amount"],
                    "status": "otp",
                    "transfer_code": "TRF_test",
                },
            },
        )

    install_mock_http(monkeypatch, handler)
    result = await PaystackTransfersClient().initiate_transfer(
        amount_kobo=19990000,
        recipient_code="RCP_test",
        reference="cp_payout_12345678901234567890",
        reason="CampusPay rep payout",
    )

    assert result.status == "otp"
    assert result.transfer_code == "TRF_test"


@pytest.mark.asyncio
async def test_verify_transfer_returns_provider_fee_kobo(monkeypatch):
    monkeypatch.setattr(
        "app.providers.paystack.transfers.settings.PAYSTACK_SECRET_KEY",
        "sk_live_test-fixture",
    )
    def handler(request):
        assert request.method == "GET"
        assert request.url.path == "/transfer/verify/cp_payout_12345678901234567890"
        return httpx.Response(
            200,
            json={
                "status": True,
                "data": {
                    "reference": "cp_payout_12345678901234567890",
                    "status": "success",
                    "domain": "live",
                    "amount": 19990000,
                    "fee_charged": 10000,
                    "transfer_code": "TRF_test",
                },
            },
        )

    install_mock_http(monkeypatch, handler)
    result = await PaystackTransfersClient().verify_transfer(
        "cp_payout_12345678901234567890"
    )

    assert result.status == "success"
    assert result.amount_kobo == 19990000
    assert result.fee_charged_kobo == 10000
    assert result.domain == "live"


@pytest.mark.asyncio
async def test_verify_transfer_rejects_environment_mismatch(monkeypatch):
    monkeypatch.setattr(
        "app.providers.paystack.transfers.settings.PAYSTACK_SECRET_KEY",
        "sk_live_test-fixture",
    )

    def handler(request):
        return httpx.Response(
            200,
            json={
                "status": True,
                "data": {
                    "reference": "cp_payout_12345678901234567890",
                    "status": "success",
                    "domain": "test",
                    "amount": 10000,
                    "fee_charged": 0,
                },
            },
        )

    install_mock_http(monkeypatch, handler)
    with pytest.raises(PaystackTransferOutcomeUnknownError):
        await PaystackTransfersClient().verify_transfer(
            "cp_payout_12345678901234567890"
        )


@pytest.mark.asyncio
async def test_definitive_rejection_redacts_account_number(monkeypatch):
    def handler(request):
        return httpx.Response(
            400,
            json={"status": False, "message": "Invalid account 1234567890"},
        )

    install_mock_http(monkeypatch, handler)
    with pytest.raises(PaystackTransferRejectedError) as error:
        await PaystackTransfersClient().create_recipient(
            name="Sanusi Ibrahim",
            account_number="1234567890",
            bank_code="044",
        )

    assert "1234567890" not in str(error.value)
    assert error.value.status_code == 400


@pytest.mark.asyncio
async def test_provider_server_error_is_unknown_outcome(monkeypatch):
    def handler(request):
        return httpx.Response(503, json={"status": False, "message": "Unavailable"})

    install_mock_http(monkeypatch, handler)
    with pytest.raises(PaystackTransferOutcomeUnknownError):
        await PaystackTransfersClient().initiate_transfer(
            amount_kobo=5000,
            recipient_code="RCP_test",
            reference="cp_payout_12345678901234567890",
            reason="Test",
        )


@pytest.mark.asyncio
async def test_list_banks_returns_only_valid_bank_rows(monkeypatch):
    def handler(request):
        assert request.method == "GET"
        assert request.url.path == "/bank"
        assert request.url.params["country"] == "nigeria"
        return httpx.Response(
            200,
            json={
                "status": True,
                "data": [
                    {"id": 1, "name": "Access Bank", "code": "044"},
                    {"name": "Invalid row"},
                ],
            },
        )

    install_mock_http(monkeypatch, handler)
    result = await PaystackTransfersClient().list_banks()

    assert [(bank.name, bank.code, bank.bank_id) for bank in result] == [
        ("Access Bank", "044", 1)
    ]


@pytest.mark.asyncio
async def test_finalize_transfer_sends_otp_only_to_paystack(monkeypatch):
    def handler(request):
        import json

        assert request.url.path == "/transfer/finalize_transfer"
        body = json.loads(request.read())
        assert body == {"transfer_code": "TRF_test", "otp": "123456"}
        return httpx.Response(
            200,
            json={
                "status": True,
                "data": {
                    "reference": "cp_payout_12345678901234567890",
                    "amount": 5000,
                    "status": "pending",
                    "transfer_code": "TRF_test",
                },
            },
        )

    install_mock_http(monkeypatch, handler)
    result = await PaystackTransfersClient().finalize_transfer(
        transfer_code="TRF_test", otp="123456"
    )

    assert result.status == "pending"
    assert result.amount_kobo == 5000


@pytest.mark.asyncio
async def test_live_payout_key_is_blocked_outside_production(monkeypatch):
    monkeypatch.setattr("app.providers.paystack.transfers.settings.APP_ENV", "staging")
    monkeypatch.setattr(
        "app.providers.paystack.transfers.settings.PAYSTACK_SECRET_KEY", "sk_live_secret"
    )

    with pytest.raises(PaystackTransferRejectedError, match="live_payouts_disabled"):
        await PaystackTransfersClient().list_banks()
