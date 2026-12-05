from unittest.mock import MagicMock

import pytest

from app.providers.paystack.transactions import (
    PaystackTransactionVerificationError,
    PaystackTransactionsClient,
)


class MockAsyncClient:
    def __init__(self, *, response):
        self.response = response

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def get(self, *_args, **_kwargs):
        return self.response


@pytest.mark.asyncio
async def test_verify_returns_paystack_transaction_only_for_matching_key_domain(monkeypatch):
    response = MagicMock(
        is_error=False,
        json=lambda: {
            "status": True,
            "data": {
                "domain": "live",
                "reference": "dva-ref",
                "amount": 50000,
                "fees": 500,
                "currency": "NGN",
            },
        },
    )
    monkeypatch.setattr(
        "app.providers.paystack.transactions.settings.PAYSTACK_SECRET_KEY",
        "sk_live_example",
    )
    monkeypatch.setattr(
        "app.providers.paystack.transactions.httpx.AsyncClient",
        lambda **_kwargs: MockAsyncClient(response=response),
    )

    transaction = await PaystackTransactionsClient().verify("dva-ref")

    assert transaction["amount"] == 50000
    assert transaction["fees"] == 500


@pytest.mark.asyncio
async def test_verify_rejects_paystack_domain_mismatch(monkeypatch):
    response = MagicMock(
        is_error=False,
        json=lambda: {"status": True, "data": {"domain": "test"}},
    )
    monkeypatch.setattr(
        "app.providers.paystack.transactions.settings.PAYSTACK_SECRET_KEY",
        "sk_live_example",
    )
    monkeypatch.setattr(
        "app.providers.paystack.transactions.httpx.AsyncClient",
        lambda **_kwargs: MockAsyncClient(response=response),
    )

    with pytest.raises(PaystackTransactionVerificationError):
        await PaystackTransactionsClient().verify("dva-ref")


@pytest.mark.asyncio
async def test_verify_fails_closed_when_key_domain_cannot_be_identified(monkeypatch):
    monkeypatch.setattr(
        "app.providers.paystack.transactions.settings.PAYSTACK_SECRET_KEY",
        "unexpected-key-format",
    )

    with pytest.raises(PaystackTransactionVerificationError):
        await PaystackTransactionsClient().verify("dva-ref")
