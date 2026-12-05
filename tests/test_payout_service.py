from unittest.mock import AsyncMock, MagicMock
from types import SimpleNamespace

import pytest

from app.models.enums import accounttype, approles, entrytype, payoutmode, payoutstatus
from app.models.ledger import LedgerAccount
from app.services.errors import (
    InsufficientRepProceedsError,
    PayoutIdempotencyConflictError,
)
from app.services.payout_service import PayoutService


def make_service():
    session = AsyncMock()
    session.add = MagicMock()
    payout_repository = MagicMock()
    payout_repository.add = MagicMock()
    idempotency_repository = MagicMock()
    idempotency_repository.get = AsyncMock(return_value=None)
    idempotency_repository.add = MagicMock()
    ledger_repository = MagicMock()
    ledger_repository.get_user_account = AsyncMock()
    ledger_repository.add_account = MagicMock()
    ledger_repository.get_journal_by_reference = AsyncMock(return_value=None)
    ledger_repository.get_accounts_for_update = AsyncMock()
    ledger_repository.add_journal = MagicMock()
    ledger_repository.flush = AsyncMock()
    user_repository = MagicMock()
    user_repository.get_user_by_id = AsyncMock(
        return_value=MagicMock(role=approles.Rep)
    )
    service = PayoutService(
        session,
        payout_repository,
        idempotency_repository,
        ledger_repository,
        user_repository,
    )
    service.ledger_service.post = AsyncMock()
    return service


@pytest.mark.asyncio
async def test_reserve_payout_moves_only_rep_proceeds_to_in_progress():
    service = make_service()
    available = LedgerAccount(
        account_id="rep-available",
        account_type=accounttype.rep_available,
        user_id="rep-1",
        balance_kobo=20_000_000,
        currency="NGN",
    )
    in_progress = LedgerAccount(
        account_id="rep-in-progress",
        account_type=accounttype.rep_payout_in_progress,
        user_id="rep-1",
        balance_kobo=0,
        currency="NGN",
    )
    service.ledger_repository.get_user_account = AsyncMock(
        side_effect=[available, in_progress]
    )
    journal_drafts = []

    async def post(draft):
        journal_drafts.append(draft)
        available.balance_kobo -= 20_000_000
        in_progress.balance_kobo += 20_000_000

    service.ledger_service.post = AsyncMock(side_effect=post)

    result = await service.reserve_payout(
        rep_id="rep-1",
        mode=payoutmode.withdraw_all,
        amount_kobo=None,
        recipient_code="RCP_test123",
        recipient_name="Supplier Name",
        recipient_bank_name="Test Bank",
        recipient_account_last4="7890",
        idempotency_key="payout-request-1",
    )

    payout = service.payout_repository.add.call_args.args[0]
    assert result.principal_kobo == 19_990_000
    assert result.transfer_fee_kobo == 5_000
    assert result.stamp_duty_kobo == 5_000
    assert result.total_debit_kobo == 20_000_000
    assert result.status == "reserved"
    assert payout.recipient_account_last4 == "7890"
    assert not hasattr(payout, "recipient_account_number")
    assert len(journal_drafts) == 1
    assert [line.account_id for line in journal_drafts[0].lines] == [
        "rep-available",
        "rep-in-progress",
    ]
    assert [line.amount_kobo for line in journal_drafts[0].lines] == [
        20_000_000,
        20_000_000,
    ]
    service.session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_same_idempotency_key_with_different_details_is_rejected():
    service = make_service()
    available = LedgerAccount(
        account_id="rep-available",
        account_type=accounttype.rep_available,
        user_id="rep-1",
        balance_kobo=20_000_000,
        currency="NGN",
    )
    in_progress = LedgerAccount(
        account_id="rep-in-progress",
        account_type=accounttype.rep_payout_in_progress,
        user_id="rep-1",
        balance_kobo=0,
        currency="NGN",
    )
    service.ledger_repository.get_user_account = AsyncMock(
        side_effect=[available, in_progress]
    )
    service.idempotency_repository.get = AsyncMock(
        return_value=MagicMock(payload_hash="different", response_body={})
    )

    with pytest.raises(PayoutIdempotencyConflictError):
        await service.reserve_payout(
            rep_id="rep-1",
            mode=payoutmode.withdraw_all,
            amount_kobo=None,
            recipient_code="RCP_test123",
            recipient_name="Supplier Name",
            recipient_bank_name="Test Bank",
        recipient_account_last4="7890",
            idempotency_key="payout-request-1",
        )

    service.payout_repository.add.assert_not_called()
    service.ledger_service.post.assert_not_awaited()


@pytest.mark.asyncio
async def test_exact_payout_fails_before_reservation_when_rep_balance_is_short():
    service = make_service()
    available = LedgerAccount(
        account_id="rep-available",
        account_type=accounttype.rep_available,
        user_id="rep-1",
        balance_kobo=20_000_000,
        currency="NGN",
    )
    in_progress = LedgerAccount(
        account_id="rep-in-progress",
        account_type=accounttype.rep_payout_in_progress,
        user_id="rep-1",
        balance_kobo=0,
        currency="NGN",
    )
    service.ledger_repository.get_user_account = AsyncMock(
        side_effect=[available, in_progress]
    )

    with pytest.raises(InsufficientRepProceedsError):
        await service.reserve_payout(
            rep_id="rep-1",
            mode=payoutmode.exact_amount,
            amount_kobo=20_000_000,
            recipient_code="RCP_test123",
            recipient_name="Supplier Name",
            recipient_bank_name="Test Bank",
            recipient_account_last4="7890",
            idempotency_key="payout-request-1",
        )

    service.payout_repository.add.assert_not_called()
    service.ledger_service.post.assert_not_awaited()
    service.session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_rejection_after_failure_was_recorded_does_not_emit_duplicate_notification():
    service = make_service()
    payout = MagicMock(status=payoutstatus.failed, payout_id="payout-1", rep_id="rep-1")
    service.payout_repository.get_by_id_for_update = AsyncMock(return_value=payout)
    service.get_payout_for_rep = AsyncMock(return_value=MagicMock())
    service.notification_service.create = MagicMock()

    await service.reject_and_release(
        payout_id="payout-1",
        idempotency_key="payout-request-1",
        failure_reason="Provider rejected transfer",
    )

    service.get_payout_for_rep.assert_awaited_once_with("payout-1", "rep-1")
    service.ledger_service.post.assert_not_awaited()
    service.notification_service.create.assert_not_called()


@pytest.mark.asyncio
async def test_reconcile_verified_success_posts_reserved_total_once_and_marks_succeeded():
    service = make_service()
    payout = SimpleNamespace(
        payout_id="payout-1",
        rep_id="rep-1",
        status=payoutstatus.review_required,
        principal_kobo=39_000,
        transfer_fee_kobo=1_000,
        stamp_duty_kobo=0,
        total_debit_kobo=40_000,
        in_progress_account_id="rep-in-progress",
        available_account_id="rep-available",
        provider_transfer_code=None,
        failure_reason="provider_amount_or_transfer_fee_mismatch_or_missing",
        resolved_at=None,
    )
    external = LedgerAccount(
        account_id="external-paystack",
        account_type=accounttype.external_paystack,
        user_id=None,
        balance_kobo=0,
        currency="NGN",
    )
    service.payout_repository.get_by_id_for_update = AsyncMock(return_value=payout)
    service.ledger_repository.get_system_account = AsyncMock(return_value=external)
    service.notification_service.create = MagicMock()

    result = await service.reconcile_verified_transfer(
        payout_id="payout-1",
        provider_status="success",
        transfer_code="TRF_verified",
    )

    draft = service.ledger_service.post.await_args.args[0]
    assert draft.reference == "payout:payout-1:settle"
    assert [line.account_id for line in draft.lines] == [
        "rep-in-progress",
        "external-paystack",
    ]
    assert [line.entry_type for line in draft.lines] == [entrytype.debit, entrytype.credit]
    assert [line.amount_kobo for line in draft.lines] == [40_000, 40_000]
    assert result == payoutstatus.succeeded.value
    assert payout.status == payoutstatus.succeeded
    assert payout.failure_reason is None
    assert payout.provider_transfer_code == "TRF_verified"
    service.session.commit.assert_awaited_once()
    service.notification_service.create.assert_called_once()
