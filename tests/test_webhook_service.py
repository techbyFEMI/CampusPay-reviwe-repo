from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.exc import IntegrityError

from app.models.enums import accounttype, payoutstatus
from app.services.errors import InvalidWebhookEventError
from app.services.webhook_service import PaystackWebhookService


@pytest.mark.asyncio
async def test_live_transfer_success_completes_payout_while_fee_reconciliation_runs():
    session = AsyncMock()
    session.add = MagicMock()
    repository = MagicMock()
    payout = MagicMock(
        status=payoutstatus.pending,
        transfer_fee_kobo=5000,
        stamp_duty_kobo=5000,
        principal_kobo=19990000,
        total_debit_kobo=20000000,
        in_progress_account_id="rep-hold",
        payout_id="payout-1",
    )
    payout.provider_reference = "payout-ref"
    payout.failure_reason = None
    payout.provider_transfer_code = None
    repository.get_rep_payout_for_update = AsyncMock(return_value=payout)
    service = PaystackWebhookService(session, repository)
    service.ledger_service.post = AsyncMock()
    service._get_or_create_ledger_account = AsyncMock(
        return_value=MagicMock(account_id="paystack-asset")
    )
    service.notification_service.create = MagicMock()

    await service._process_transfer_result(
        "transfer.success",
        {
            "reference": "payout-ref",
            "amount": 19990000,
            "fee_charged": 5000,
            "domain": "live",
            "transfer_code": "TRF_1",
        },
    )

    assert payout.status == payoutstatus.succeeded
    assert payout.failure_reason == "provider_fee_pending"
    assert payout.provider_transfer_code == "TRF_1"
    service.ledger_service.post.assert_awaited_once()
    service.notification_service.create.assert_called_once()

    await service._process_transfer_result(
        "transfer.success",
        {
            "reference": "payout-ref",
            "amount": 19990000,
            "fee_charged": 5000,
            "domain": "live",
            "transfer_code": "TRF_1",
        },
    )

    service.ledger_service.post.assert_awaited_once()
    service.notification_service.create.assert_called_once()


@pytest.mark.asyncio
async def test_transfer_failure_releases_reservation_to_same_rep():
    session = AsyncMock()
    session.add = MagicMock()
    repository = MagicMock()
    payout = MagicMock(
        status=payoutstatus.pending,
        total_debit_kobo=100000,
        in_progress_account_id="rep-hold",
        available_account_id="rep-available",
        payout_id="payout-2",
    )
    payout.failure_reason = None
    payout.provider_transfer_code = None
    repository.get_rep_payout_for_update = AsyncMock(return_value=payout)
    service = PaystackWebhookService(session, repository)
    service.ledger_service.post = AsyncMock()

    await service._process_transfer_result(
        "transfer.failed", {"reference": "payout-ref", "reason": "Bank rejected"}
    )

    assert payout.status == payoutstatus.failed
    assert payout.failure_reason == "Bank rejected"
    draft = service.ledger_service.post.await_args.args[0]
    assert draft.reference == "payout:payout-2:release"
    assert {line.account_id for line in draft.lines} == {
        "rep-hold",
        "rep-available",
    }


@pytest.mark.asyncio
async def test_transfer_failure_replay_does_not_create_duplicate_failure_notification():
    session = AsyncMock()
    session.add = MagicMock()
    repository = MagicMock()
    payout = MagicMock(status=payoutstatus.failed, payout_id="payout-2")
    repository.get_rep_payout_for_update = AsyncMock(return_value=payout)
    service = PaystackWebhookService(session, repository)
    service.ledger_service.post = AsyncMock()
    service.notification_service.create = MagicMock()

    await service._process_transfer_result(
        "transfer.failed", {"reference": "payout-ref", "reason": "Bank rejected"}
    )

    service.ledger_service.post.assert_not_awaited()
    service.notification_service.create.assert_not_called()


@pytest.mark.asyncio
async def test_transfer_success_with_unexpected_fee_is_held_for_review():
    session = AsyncMock()
    session.add = MagicMock()
    repository = MagicMock()
    payout = MagicMock(
        status=payoutstatus.pending,
        transfer_fee_kobo=5000,
        stamp_duty_kobo=5000,
    )
    payout.failure_reason = None
    payout.provider_transfer_code = None
    repository.get_rep_payout_for_update = AsyncMock(return_value=payout)
    service = PaystackWebhookService(session, repository)
    service.ledger_service.post = AsyncMock()

    await service._process_transfer_result(
        "transfer.success",
        {"reference": "payout-ref", "amount": 100000, "fee_charged": 5000},
    )

    assert payout.status == payoutstatus.review_required
    assert payout.failure_reason == "provider_amount_or_transfer_fee_mismatch_or_missing"
    service.ledger_service.post.assert_not_awaited()


@pytest.mark.asyncio
async def test_live_success_with_zero_webhook_fee_still_completes_payout():
    session = AsyncMock()
    session.add = MagicMock()
    repository = MagicMock()
    payout = MagicMock(
        status=payoutstatus.pending,
        transfer_fee_kobo=1000,
        stamp_duty_kobo=0,
        principal_kobo=30000,
        total_debit_kobo=31000,
        in_progress_account_id="rep-hold",
        payout_id="payout-live",
    )
    payout.failure_reason = None
    payout.provider_transfer_code = None
    repository.get_rep_payout_for_update = AsyncMock(return_value=payout)
    service = PaystackWebhookService(session, repository)
    service.ledger_service.post = AsyncMock()
    service._get_or_create_ledger_account = AsyncMock(
        return_value=MagicMock(account_id="paystack-asset")
    )
    service.notification_service.create = MagicMock()

    await service._process_transfer_result(
        "transfer.success",
        {
            "reference": "payout-ref",
            "amount": 30000,
            "fee_charged": 0,
            "domain": "live",
            "transfer_code": "TRF_live",
        },
    )

    assert payout.status == payoutstatus.succeeded
    assert payout.failure_reason == "provider_fee_pending"
    assert payout.provider_transfer_code == "TRF_live"
    service.ledger_service.post.assert_awaited_once()
    service.notification_service.create.assert_called_once()


@pytest.mark.asyncio
async def test_test_domain_transfer_with_zero_provider_fee_settles_simulated_payout():
    session = AsyncMock()
    session.add = MagicMock()
    repository = MagicMock()
    payout = MagicMock(
        status=payoutstatus.pending,
        transfer_fee_kobo=5000,
        stamp_duty_kobo=5000,
        principal_kobo=19990000,
        total_debit_kobo=20000000,
        in_progress_account_id="rep-hold",
        payout_id="payout-test",
    )
    payout.provider_reference = "payout-test-ref"
    payout.failure_reason = None
    payout.provider_transfer_code = None
    repository.get_rep_payout_for_update = AsyncMock(return_value=payout)
    service = PaystackWebhookService(session, repository)
    service.ledger_service.post = AsyncMock()
    service._get_or_create_ledger_account = AsyncMock(
        return_value=MagicMock(account_id="paystack-asset")
    )

    await service._process_transfer_result(
        "transfer.success",
        {
            "reference": "payout-test-ref",
            "amount": 19990000,
            "fee_charged": 0,
            "domain": "test",
            "transfer_code": "TRF_test",
        },
    )

    assert payout.status == payoutstatus.succeeded
    service.ledger_service.post.assert_awaited_once()


@pytest.mark.asyncio
async def test_transfer_reversal_after_success_requires_reconciliation():
    session = AsyncMock()
    session.add = MagicMock()
    repository = MagicMock()
    payout = MagicMock(status=payoutstatus.succeeded)
    payout.failure_reason = None
    payout.provider_transfer_code = "TRF_1"
    repository.get_rep_payout_for_update = AsyncMock(return_value=payout)
    service = PaystackWebhookService(session, repository)
    service.ledger_service.post = AsyncMock()

    await service._process_transfer_result(
        "transfer.reversed", {"reference": "payout-ref", "transfer_code": "TRF_1"}
    )

    assert payout.status == payoutstatus.review_required
    assert payout.failure_reason == "provider_reversal_requires_reconciliation"
    service.ledger_service.post.assert_not_awaited()


@pytest.mark.asyncio
async def test_malformed_verified_charge_rolls_back_webhook_event():
    session = AsyncMock()
    session.add = MagicMock()
    repository = MagicMock()
    repository.commit = AsyncMock()
    repository.rollback = AsyncMock()
    service = PaystackWebhookService(session, repository)

    with pytest.raises(InvalidWebhookEventError):
        await service.process_event(
            {"event": "charge.success", "data": {"amount": 0}}, b"{}"
        )

    repository.rollback.assert_awaited_once()
    repository.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_charge_success_credits_wallet_and_posts_ledger_accounts():
    session = AsyncMock()
    session.add = MagicMock()
    repository = MagicMock()
    dva = MagicMock(owner_user_id="student-1")
    wallet = MagicMock(balance_kobo=1000)
    student_ledger = MagicMock(balance_kobo=1000)
    provider_ledger = MagicMock(balance_kobo=0)
    repository.get_dva_by_customer_code = AsyncMock(return_value=dva)
    repository.get_wallet_for_update = AsyncMock(return_value=wallet)
    repository.get_ledger_account = AsyncMock(
        side_effect=[student_ledger, provider_ledger]
    )
    transaction_client = MagicMock()
    transaction_client.verify = AsyncMock(
        return_value={
            "status": "success",
            "reference": "charge-1",
            "amount": 2500,
            "fees": 25,
            "currency": "NGN",
            "customer": {"customer_code": "CUS_1"},
        }
    )
    service = PaystackWebhookService(session, repository, transaction_client)

    await service._process_wallet_funding(
        "charge-1",
        {
            "reference": "charge-1",
            "customer": {"customer_code": "CUS_1"},
            "amount": 2500,
        },
    )

    assert wallet.balance_kobo == 3475
    assert student_ledger.balance_kobo == 3475
    assert provider_ledger.balance_kobo == 2475
    transaction_client.verify.assert_awaited_once_with("charge-1")
    assert all(
        call.kwargs["for_update"]
        for call in repository.get_ledger_account.await_args_list
    )
    repository.get_ledger_account.assert_any_await(
        account_type=accounttype.student_wallet,
        user_id="student-1",
        currency="NGN",
        for_update=True,
    )
    repository.add_journal_entries.assert_called_once()


@pytest.mark.asyncio
async def test_charge_success_credits_exact_verified_net_for_live_dva_payment():
    session = AsyncMock()
    session.add = MagicMock()
    repository = MagicMock()
    dva = MagicMock(owner_user_id="student-live")
    wallet = MagicMock(balance_kobo=0)
    student_ledger = MagicMock(balance_kobo=0)
    provider_ledger = MagicMock(balance_kobo=0)
    repository.get_dva_by_customer_code = AsyncMock(return_value=dva)
    repository.get_wallet_for_update = AsyncMock(return_value=wallet)
    repository.get_ledger_account = AsyncMock(
        side_effect=[student_ledger, provider_ledger]
    )
    transaction_client = MagicMock()
    transaction_client.verify = AsyncMock(
        return_value={
            "status": "success",
            "reference": "090405261109200702750212152165",
            "amount": 35000,
            "fees": 350,
            "currency": "NGN",
            "customer": {"customer_code": "CUS_LIVE"},
        }
    )
    service = PaystackWebhookService(session, repository, transaction_client)

    await service._process_wallet_funding(
        "090405261109200702750212152165",
        {
            "reference": "090405261109200702750212152165",
            "customer": {"customer_code": "CUS_LIVE"},
            "amount": 35000,
        },
    )

    assert wallet.balance_kobo == 34650
    assert student_ledger.balance_kobo == 34650
    assert provider_ledger.balance_kobo == 34650
    journal_entries = repository.add_journal_entries.call_args.args[0]
    assert [entry.amount_kobo for entry in journal_entries] == [34650, 34650]
    transaction_client.verify.assert_awaited_once_with(
        "090405261109200702750212152165"
    )


@pytest.mark.asyncio
async def test_concurrent_first_use_of_ledger_account_reuses_winner():
    session = AsyncMock()
    session.add = MagicMock()
    session.flush = AsyncMock(
        side_effect=IntegrityError("insert", {}, Exception("unique conflict"))
    )

    class Savepoint:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return False

    session.begin_nested = MagicMock(return_value=Savepoint())
    repository = MagicMock()
    winner_account = MagicMock(account_id="shared-paystack-account")
    repository.get_ledger_account = AsyncMock(
        side_effect=[None, winner_account]
    )
    service = PaystackWebhookService(session, repository)

    account = await service._get_or_create_ledger_account(
        accounttype.external_paystack, None
    )

    assert account is winner_account
    assert repository.get_ledger_account.await_count == 2
    assert all(
        call.kwargs["for_update"]
        for call in repository.get_ledger_account.await_args_list
    )


@pytest.mark.asyncio
async def test_charge_success_without_provider_verification_does_not_credit_wallet():
    session = AsyncMock()
    session.add = MagicMock()
    repository = MagicMock()
    service = PaystackWebhookService(session, repository)

    with pytest.raises(InvalidWebhookEventError) as exc_info:
        await service._process_wallet_funding(
            "charge-1",
            {
                "reference": "charge-1",
                "customer": {"customer_code": "CUS_1"},
                "amount": 2500,
                "fees": 25,
            },
        )

    assert exc_info.value.status_code == 503
    repository.get_dva_by_customer_code.assert_not_called()
