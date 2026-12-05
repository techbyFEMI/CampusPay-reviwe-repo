from unittest.mock import AsyncMock, MagicMock

import jwt
import pytest

from app.core.config import settings
from app.models.enums import accounttype, approles, deliverystat, paymentstat
from app.models.ledger import LedgerAccount
from app.models.notifications import Notification
from app.models.wallet import wallets
from app.services.errors import (
    IdempotencyConflictError,
    InsufficientWalletBalanceError,
)
from app.services.order_service import OrderService


def order_service():
    session = AsyncMock()
    session.add = MagicMock()
    order_repository = MagicMock()
    user_repository = MagicMock()
    wallet_repository = MagicMock()
    ledger_repository = MagicMock()
    ledger_repository.get_user_account = AsyncMock()
    ledger_repository.get_system_account = AsyncMock(
        return_value=LedgerAccount(
            account_id="platform-account",
            account_type=accounttype.platform_revenue,
            user_id=None,
            balance_kobo=0,
            currency="NGN",
        )
    )
    ledger_repository.add_account = MagicMock()
    ledger_repository.get_journal_by_reference = AsyncMock(return_value=None)
    ledger_repository.get_accounts_for_update = AsyncMock()
    ledger_repository.add_journal = MagicMock()
    ledger_repository.flush = AsyncMock()
    service = OrderService(
        session,
        order_repository,
        user_repository,
        wallet_repository,
        ledger_repository,
    )
    service.feature_flag_service.is_cashback_enabled = AsyncMock(return_value=(False, 1))
    service.ledger_service.post = AsyncMock()
    return service


def test_order_idempotency_replay_rejects_changed_payload():
    cached = MagicMock(payload_hash="original", response_body={})

    with pytest.raises(IdempotencyConflictError):
        OrderService._validate_idempotency_replay(cached, "changed")


@pytest.mark.asyncio
async def test_place_order_debits_student_and_credits_rep_atomically(monkeypatch):
    service = order_service()
    student_id = "student-1"
    rep_id = "rep-1"
    student = MagicMock(
        role=approles.Student,
        transaction_pin_hash="test-hash",
    )
    rep = MagicMock(role=approles.Rep, user_id=rep_id)
    product = MagicMock(
        product_id="product-1", name="Course manual", price_kobo=250_000
    )
    wallet = wallets(user_id=student_id, balance_kobo=300_000, currency="NGN")
    student_account = LedgerAccount(
        account_id="student-account",
        account_type=accounttype.student_wallet,
        user_id=student_id,
        balance_kobo=300_000,
        currency="NGN",
    )
    rep_account = LedgerAccount(
        account_id="rep-account",
        account_type=accounttype.rep_clearing,
        user_id=rep_id,
        balance_kobo=0,
        currency="NGN",
    )
    service.user_repository.get_user_by_id = AsyncMock(side_effect=[student, rep])
    service.order_repository.get_available_product = AsyncMock(return_value=product)
    service.order_repository.get_idempotency_key = AsyncMock(return_value=None)
    service.order_repository.add_order = MagicMock(
        side_effect=lambda order: setattr(order, "order_id", "order-1")
    )
    service.wallet_repository.get_wallet_for_update = AsyncMock(return_value=wallet)
    service.ledger_service.repository.get_user_account = AsyncMock(
        side_effect=[student_account, rep_account]
    )
    posted = []

    async def post(draft):
        posted.append(draft)
        student_account.balance_kobo -= 252_000
        rep_account.balance_kobo += 250_000

    service.ledger_service.post = AsyncMock(side_effect=post)
    monkeypatch.setattr(service, "_verify_transaction_pin", AsyncMock())

    response = await service.place_order(
        student_id=student_id,
        rep_id=rep_id,
        product_id="product-1",
        pin="1234",
        idempotency_key=None,
    )

    assert response.order_id == "order-1"
    assert response.total_charge_kobo == 252_000
    assert response.cashback_kobo == 0
    assert response.cashback_awarded is False
    assert response.payment_status == paymentstat.approved.value
    assert wallet.balance_kobo == 48_000
    assert len(posted) == 1
    assert [line.amount_kobo for line in posted[0].lines] == [252_000, 250_000, 2_000]
    assert service.session.commit.await_count == 1
    notifications = [
        call.args[0]
        for call in service.session.add.call_args_list
        if isinstance(call.args[0], Notification)
    ]
    assert {(item.recipient_user_id, item.event_type) for item in notifications} == {
        (student_id, "order.paid"),
        (rep_id, "order.paid"),
    }


@pytest.mark.asyncio
async def test_place_order_rejects_insufficient_wallet_before_creating_order(monkeypatch):
    service = order_service()
    student = MagicMock(role=approles.Student, transaction_pin_hash="test-hash")
    rep = MagicMock(role=approles.Rep, user_id="rep-1")
    product = MagicMock(
        product_id="product-1", name="Course manual", price_kobo=250_000
    )
    wallet = wallets(user_id="student-1", balance_kobo=251_999, currency="NGN")
    student_account = LedgerAccount(
        account_id="student-account",
        account_type=accounttype.student_wallet,
        user_id="student-1",
        balance_kobo=251_999,
        currency="NGN",
    )
    rep_account = LedgerAccount(
        account_id="rep-account",
        account_type=accounttype.rep_clearing,
        user_id="rep-1",
        balance_kobo=0,
        currency="NGN",
    )
    service.user_repository.get_user_by_id = AsyncMock(side_effect=[student, rep])
    service.order_repository.get_available_product = AsyncMock(return_value=product)
    service.order_repository.get_idempotency_key = AsyncMock(return_value=None)
    service.order_repository.add_order = MagicMock()
    service.wallet_repository.get_wallet_for_update = AsyncMock(return_value=wallet)
    service.ledger_service.repository.get_user_account = AsyncMock(
        side_effect=[student_account, rep_account]
    )
    monkeypatch.setattr(service, "_verify_transaction_pin", AsyncMock())

    with pytest.raises(InsufficientWalletBalanceError):
        await service.place_order(
            student_id="student-1",
            rep_id="rep-1",
            product_id="product-1",
            pin="1234",
            idempotency_key=None,
        )

    service.order_repository.add_order.assert_not_called()
    service.ledger_service.post.assert_not_awaited()
    service.session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_enabled_cashback_posts_five_naira_reward_once_with_order(monkeypatch):
    service = order_service()
    student_id = "student-1"
    rep_id = "rep-1"
    student = MagicMock(role=approles.Student, transaction_pin_hash="test-hash")
    rep = MagicMock(role=approles.Rep, user_id=rep_id)
    product = MagicMock(product_id="product-1", name="Manual", price_kobo=250_000)
    wallet = wallets(user_id=student_id, balance_kobo=300_000, currency="NGN")
    student_account = LedgerAccount(
        account_id="student-account",
        account_type=accounttype.student_wallet,
        user_id=student_id,
        balance_kobo=300_000,
        currency="NGN",
    )
    rep_account = LedgerAccount(
        account_id="rep-account",
        account_type=accounttype.rep_clearing,
        user_id=rep_id,
        balance_kobo=0,
        currency="NGN",
    )
    cashback_account = LedgerAccount(
        account_id="cashback-account",
        account_type=accounttype.cashback_obligation,
        user_id=student_id,
        balance_kobo=0,
        currency="NGN",
    )
    service.user_repository.get_user_by_id = AsyncMock(side_effect=[student, rep])
    service.order_repository.get_available_product = AsyncMock(return_value=product)
    service.order_repository.get_idempotency_key = AsyncMock(return_value=None)
    service.order_repository.add_order = MagicMock(
        side_effect=lambda order: setattr(order, "order_id", "order-cashback")
    )
    service.wallet_repository.get_wallet_for_update = AsyncMock(return_value=wallet)
    service.feature_flag_service.is_cashback_enabled = AsyncMock(return_value=(True, 3))
    service.ledger_service.repository.get_user_account = AsyncMock(
        side_effect=[student_account, rep_account, cashback_account]
    )
    posted = []

    async def post(draft):
        posted.append(draft)
        for line in draft.lines:
            if line.account_id == student_account.account_id:
                student_account.balance_kobo += (
                    line.amount_kobo if line.entry_type.value == "credit" else -line.amount_kobo
                )
            elif line.account_id == rep_account.account_id:
                rep_account.balance_kobo += line.amount_kobo

    service.ledger_service.post = AsyncMock(side_effect=post)
    monkeypatch.setattr(service, "_verify_transaction_pin", AsyncMock())

    response = await service.place_order(
        student_id=student_id,
        rep_id=rep_id,
        product_id="product-1",
        pin="1234",
        idempotency_key=None,
    )

    assert response.total_charge_kobo == 252_000
    assert response.cashback_kobo == 500
    assert response.cashback_awarded is True
    assert wallet.balance_kobo == 48_500
    assert len(posted) == 2
    notifications = [
        call.args[0]
        for call in service.session.add.call_args_list
        if isinstance(call.args[0], Notification)
    ]
    assert any(item.event_type == "cashback.credited" for item in notifications)
    assert posted[0].reference == "order:order-cashback:payment"
    assert posted[0].reason == "student_order_payment"
    assert [line.amount_kobo for line in posted[0].lines] == [252_000, 250_000, 1_500, 500]
    assert posted[1].reference == "order:order-cashback:cashback"
    assert posted[1].reason == "order_cashback_award"
    assert [line.amount_kobo for line in posted[1].lines] == [500, 500]
    service.session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_qr_confirmation_only_changes_delivery_state():
    service = order_service()
    order = MagicMock(
        order_id="order-1",
        student_id="student-1",
        rep_id="rep-1",
        payment_status=paymentstat.approved,
        delivery_status=deliverystat.awaiting_delivery,
        delivered_at=None,
        item_description="Course manual",
    )
    service.order_repository.get_order_for_update = AsyncMock(return_value=order)
    service.user_repository.get_user_by_id = AsyncMock(
        return_value=MagicMock(full_name="Student Name", matric_number="DTS/25/1")
    )
    token = jwt.encode(
        {"order_id": "order-1", "rep_id": "rep-1", "student_id": "student-1"},
        settings.QR_SECRET_KEY,
        algorithm="HS256",
    )

    response = await service.confirm_delivery("order-1", token, "rep-1")

    assert response["delivery_status"] == deliverystat.delivered.value
    assert order.delivery_status == deliverystat.delivered
    service.session.commit.assert_awaited_once()
    service.ledger_service.post.assert_not_awaited()
