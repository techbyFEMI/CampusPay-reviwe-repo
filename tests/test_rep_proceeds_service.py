from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.models.enums import accounttype, paymentstat
from app.models.ledger import LedgerAccount
from app.services.rep_proceeds_service import RepProceedsService


@pytest.mark.asyncio
async def test_matured_rep_proceeds_move_once_from_clearing_to_available():
    order = SimpleNamespace(
        order_id="order-1",
        rep_id="rep-1",
        payment_status=paymentstat.approved,
        created_at=datetime.now(timezone.utc) - timedelta(hours=25),
        rep_proceeds_released_at=None,
        item_price_kobo=12_300,
    )
    session = AsyncMock()
    session.execute = AsyncMock(return_value=SimpleNamespace(
        scalars=lambda: SimpleNamespace(all=lambda: [order])
    ))
    ledger = MagicMock()
    clearing = LedgerAccount(
        account_id="clearing",
        account_type=accounttype.rep_clearing,
        user_id="rep-1",
        balance_kobo=12_300,
        currency="NGN",
    )
    available = LedgerAccount(
        account_id="available",
        account_type=accounttype.rep_available,
        user_id="rep-1",
        balance_kobo=0,
        currency="NGN",
    )
    ledger.get_user_account = AsyncMock(side_effect=[clearing, available])
    service = RepProceedsService(session, ledger)
    posted = []

    async def post(draft):
        posted.append(draft)
        clearing.balance_kobo -= draft.lines[0].amount_kobo
        available.balance_kobo += draft.lines[1].amount_kobo

    service.ledger_service.post = AsyncMock(side_effect=post)

    released = await service.release_matured("rep-1")

    assert released == 1
    assert order.rep_proceeds_released_at is not None
    assert clearing.balance_kobo == 0
    assert available.balance_kobo == 12_300
    assert posted[0].reference == "order:order-1:rep_proceeds_clearance"
    assert [line.amount_kobo for line in posted[0].lines] == [12_300, 12_300]
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_balance_separates_clearing_proceeds_from_reserved_payouts():
    now = datetime.now(timezone.utc)
    next_purchase_at = now - timedelta(hours=2)
    latest_purchase_at = now - timedelta(minutes=30)
    summary = SimpleNamespace(
        lifetime_earned_kobo=58_000,
        next_uncleared_purchase_at=next_purchase_at,
        latest_uncleared_purchase_at=latest_purchase_at,
    )
    session = AsyncMock()
    session.execute = AsyncMock(
        return_value=SimpleNamespace(one=lambda: summary)
    )
    ledger = MagicMock()
    available = SimpleNamespace(balance_kobo=9_000)
    clearing = SimpleNamespace(balance_kobo=12_000)
    payout_processing = SimpleNamespace(balance_kobo=29_000)
    ledger.get_user_account = AsyncMock(
        side_effect=[available, clearing, payout_processing]
    )
    service = RepProceedsService(session, ledger)
    service.release_matured = AsyncMock(return_value=0)

    balance = await service.balance("rep-1")

    assert balance["available_balance_kobo"] == 9_000
    assert balance["clearing_balance_kobo"] == 12_000
    assert balance["in_progress_balance_kobo"] == 29_000
    assert balance["payout_processing_balance_kobo"] == 29_000
    # Lifetime earnings include successful purchases already withdrawn, so
    # they can exceed the current available, clearing, and in-progress balances.
    assert balance["earned_balance_kobo"] == 58_000
    assert balance["next_release_at"] == next_purchase_at + timedelta(hours=24)
    assert balance["latest_release_at"] == latest_purchase_at + timedelta(hours=24)
