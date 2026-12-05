from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.wallet_service import WalletService


def ledger_row(reason, *, item_name=None, student_name=None):
    entry = SimpleNamespace(
        entry_type=SimpleNamespace(value="credit"),
        amount_kobo=50_000,
    )
    journal = SimpleNamespace(
        reason=reason,
        created_at=datetime(2026, 10, 29, 1, 42, tzinfo=timezone.utc),
    )
    return entry, journal, item_name, student_name


@pytest.mark.asyncio
async def test_list_transactions_labels_order_payment_with_student_and_item():
    repository = AsyncMock()
    repository.list_transactions.return_value = [
        ledger_row(
            "student_order_payment",
            item_name="Engineering Mathematics Notes",
            student_name="Amina Bello",
        ),
        ledger_row("student_wallet_funding"),
    ]

    transactions = await WalletService(repository).list_transactions("rep-1")

    assert transactions[0].description == "Amina Bello | Engineering Mathematics Notes"
    assert transactions[0].student_name == "Amina Bello"
    assert transactions[0].item_name == "Engineering Mathematics Notes"
    assert transactions[1].description == "student_wallet_funding"
    assert transactions[1].student_name is None
    assert transactions[1].item_name is None
