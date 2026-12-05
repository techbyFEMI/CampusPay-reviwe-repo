import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from datetime import datetime, timezone

import pytest

from app.models.enums import approles, payoutmode, payoutstatus
from app.providers.paystack.transfers import (
    Bank,
    PaystackTransferRejectedError,
    ResolvedBankAccount,
    TransferInitiation,
    TransferRecipient,
    VerifiedTransfer,
    VerifiedTransferCharges,
)
from app.schemas.payouts import PayoutQuoteResponse, ReservePayoutRequest
from app.services.errors import (
    InvalidTransactionPinError,
    PayoutConfirmationMismatchError,
    PayoutRequestInProgressError,
)
from app.services.payout_workflow_service import PayoutWorkflowService


def make_workflow(request=None):
    request = request or ReservePayoutRequest(
        mode="exact_amount",
        amount_kobo=2_500_000,
        bank_code="058",
        recipient_account_number="0123456789",
        pin="1234",
        confirmed_account_name="Adebayo Femi",
        confirmed_total_debit_kobo=2_507_500,
        idempotency_key="payout-test-key-1",
    )
    response = PayoutQuoteResponse(
        payout_id="payout-1",
        provider_reference="cp_payout_12345678901234567890",
        mode=request.mode,
        principal_kobo=2_500_000,
        transfer_fee_kobo=2_500,
        stamp_duty_kobo=5_000,
        total_debit_kobo=2_507_500,
        remaining_balance_kobo=492_500,
        recipient_name="Adebayo Femi",
        recipient_bank_name="GTBank",
        recipient_account_last4="6789",
        status="reserved",
    )
    provider = MagicMock()
    provider.list_banks = AsyncMock(return_value=[Bank("GTBank", "058", 1)])
    provider.resolve_bank_account = AsyncMock(
        return_value=ResolvedBankAccount("0123456789", "Adebayo Femi", 1)
    )
    provider.create_recipient = AsyncMock(
        return_value=TransferRecipient("RCP_test", "Adebayo Femi", "GTBank", "6789")
    )
    provider.initiate_transfer = AsyncMock(
        return_value=TransferInitiation(
            "cp_payout_12345678901234567890", "pending", "TRF_test", 2_500_000
        )
    )
    provider.finalize_transfer = AsyncMock(
        return_value=TransferInitiation(
            "cp_payout_12345678901234567890", "pending", "TRF_test", 2_500_000
        )
    )
    provider.verify_transfer = AsyncMock()
    provider.get_transfer_charges = AsyncMock(
        return_value=VerifiedTransferCharges(
            transfer_fee_kobo=2_500,
            stamp_duty_kobo=5_000,
        )
    )

    payout = SimpleNamespace(
        payout_id="payout-1",
        provider_reference="cp_payout_12345678901234567890",
        recipient_code="RCP_test",
        principal_kobo=2_500_000,
        transfer_fee_kobo=2_500,
        status=payoutstatus.reserved,
        provider_transfer_code=None,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
        stamp_duty_kobo=5_000,
        rep_id="rep-1",
    )
    payout_service = MagicMock()
    payout_service.session = MagicMock()
    payout_service.session.rollback = AsyncMock()
    payout_service.session.commit = AsyncMock()
    payout_service.reserve_payout = AsyncMock(return_value=response)
    payout_service.get_payout_for_rep = AsyncMock(return_value=response)
    payout_service.record_provider_state = AsyncMock(return_value=response)
    payout_service.reject_and_release = AsyncMock(return_value=response)
    payout_service.reconcile_verified_transfer = AsyncMock(
        return_value=payoutstatus.succeeded.value
    )
    payout_repository = MagicMock()
    payout_repository.get_by_id = AsyncMock(return_value=payout)
    payout_repository.get_by_id_for_update = AsyncMock(return_value=payout)
    payout_repository.claim_provider_dispatch = AsyncMock(return_value=payout)
    idempotency_repository = MagicMock()
    idempotency_repository.get = AsyncMock(return_value=None)
    idempotency_repository.claim_payout_request = AsyncMock(return_value=True)
    idempotency_repository.release_payout_request_claim = AsyncMock(return_value=True)
    ledger_repository = MagicMock()
    ledger_repository.get_user_account = AsyncMock(
        return_value=SimpleNamespace(balance_kobo=3_000_000)
    )
    user_repository = MagicMock()
    user_repository.get_user_by_id = AsyncMock(
        return_value=SimpleNamespace(role=approles.Rep)
    )

    workflow = PayoutWorkflowService(
        payout_service=payout_service,
        provider=provider,
        payout_repository=payout_repository,
        idempotency_repository=idempotency_repository,
        ledger_repository=ledger_repository,
        user_repository=user_repository,
    )
    workflow._verify_payout_pin = AsyncMock()
    workflow.proceeds_service.release_matured = AsyncMock(return_value=0)
    return workflow, request, response, payout, provider, payout_service


@pytest.mark.asyncio
async def test_quote_returns_confirmed_account_and_fee_breakdown():
    workflow, request, _, _, _, _ = make_workflow()

    quote = await workflow.quote("rep-1", request)

    assert quote.principal_kobo == 2_500_000
    assert quote.transfer_fee_kobo == 2_500
    assert quote.stamp_duty_kobo == 5_000
    assert quote.total_debit_kobo == 2_507_500
    assert quote.recipient_name == "Adebayo Femi"
    assert quote.recipient_bank_name == "GTBank"
    assert quote.recipient_account_last4 == "6789"


@pytest.mark.asyncio
async def test_request_confirms_account_before_reserving_and_initiating():
    workflow, request, response, _, provider, payout_service = make_workflow()

    result = await workflow.request_payout("rep-1", request)

    assert result is response
    payout_service.reserve_payout.assert_awaited_once()
    provider.create_recipient.assert_awaited_once_with(
        name="Adebayo Femi",
        account_number="0123456789",
        bank_code="058",
    )
    provider.initiate_transfer.assert_awaited_once_with(
        amount_kobo=2_500_000,
        recipient_code="RCP_test",
        reference="cp_payout_12345678901234567890",
        reason="CampusPay course representative payout",
    )
    payout_service.record_provider_state.assert_awaited_once()


@pytest.mark.asyncio
async def test_concurrent_idempotent_requests_initiate_provider_transfer_once():
    workflow, request, response, payout, provider, payout_service = make_workflow()
    payload_hash = workflow._request_hash(request)
    cached = SimpleNamespace(
        payload_hash=payload_hash,
        response_body=response.model_dump(mode="json"),
    )
    workflow.idempotency_repository.get = AsyncMock(return_value=cached)

    claim_lock = asyncio.Lock()
    second_claim_attempted = asyncio.Event()
    claim_count = 0
    dispatch_state = "ready"

    async def claim_provider_dispatch(_payout_id):
        nonlocal claim_count, dispatch_state
        async with claim_lock:
            claim_count += 1
            if claim_count == 2:
                second_claim_attempted.set()
            if dispatch_state != "ready":
                return None
            dispatch_state = "in_progress"
            return payout

    workflow.payout_repository.claim_provider_dispatch = claim_provider_dispatch

    async def initiate_transfer(**_kwargs):
        await second_claim_attempted.wait()
        return TransferInitiation(
            "cp_payout_12345678901234567890", "pending", "TRF_test", 2_500_000
        )

    provider.initiate_transfer = AsyncMock(side_effect=initiate_transfer)

    async def record_provider_state(**_kwargs):
        payout.status = payoutstatus.pending
        payout.provider_dispatch_state = "accepted"
        payout.updated_at = datetime.now(timezone.utc)
        response.status = payoutstatus.pending.value
        return response

    payout_service.record_provider_state = AsyncMock(side_effect=record_provider_state)

    results = await asyncio.gather(
        workflow.request_payout("rep-1", request),
        workflow.request_payout("rep-1", request),
    )

    assert len(results) == 2
    assert claim_count == 2
    provider.initiate_transfer.assert_awaited_once()
    payout_service.record_provider_state.assert_awaited_once()


@pytest.mark.asyncio
async def test_concurrent_same_key_claims_before_creating_paystack_recipient():
    workflow, request, response, _, provider, payout_service = make_workflow()
    payload_hash = workflow._request_hash(request)
    lock = asyncio.Lock()
    claim_attempted_twice = asyncio.Event()
    claim_attempts = 0
    claim_record = None
    recipient_calls = 0

    async def get_claim(_rep_id, _key):
        return claim_record

    async def claim_request(rep_id, key, received_hash, claim_token):
        nonlocal claim_attempts, claim_record
        async with lock:
            claim_attempts += 1
            if claim_attempts == 2:
                claim_attempted_twice.set()
            if claim_record is not None:
                return False
            claim_record = SimpleNamespace(
                payload_hash=received_hash,
                response_body={
                    "workflow_state": "processing",
                    "claim_token": claim_token,
                },
            )
            return True

    async def resolve_account(**kwargs):
        await claim_attempted_twice.wait()
        return ResolvedBankAccount("0123456789", "Adebayo Femi", 1)

    async def create_recipient(**kwargs):
        nonlocal recipient_calls
        recipient_calls += 1
        return TransferRecipient("RCP_test", "Adebayo Femi", "GTBank", "6789")

    workflow.idempotency_repository.get = AsyncMock(side_effect=get_claim)
    workflow.idempotency_repository.claim_payout_request = AsyncMock(
        side_effect=claim_request
    )
    workflow.provider.resolve_bank_account = AsyncMock(side_effect=resolve_account)
    workflow.provider.create_recipient = AsyncMock(side_effect=create_recipient)

    results = await asyncio.gather(
        workflow.request_payout("rep-1", request),
        workflow.request_payout("rep-1", request),
        return_exceptions=True,
    )

    assert claim_attempts == 2
    assert sum(isinstance(result, PayoutRequestInProgressError) for result in results) == 1
    assert recipient_calls == 1
    provider.initiate_transfer.assert_awaited_once()
    payout_service.reserve_payout.assert_awaited_once()


@pytest.mark.asyncio
async def test_ambiguous_provider_outcome_is_not_retried_by_idempotent_request():
    workflow, request, response, payout, provider, payout_service = make_workflow()
    payload_hash = workflow._request_hash(request)
    response.status = payoutstatus.outcome_unknown.value
    cached = SimpleNamespace(
        payload_hash=payload_hash,
        response_body=response.model_dump(mode="json"),
    )
    workflow.idempotency_repository.get = AsyncMock(return_value=cached)
    payout.status = payoutstatus.outcome_unknown
    workflow.payout_repository.claim_provider_dispatch = AsyncMock(return_value=None)
    payout_service.get_payout_for_rep = AsyncMock(return_value=response)

    result = await workflow.request_payout("rep-1", request)

    assert result.status == payoutstatus.outcome_unknown.value
    provider.initiate_transfer.assert_not_awaited()
    payout_service.get_payout_for_rep.assert_awaited_once_with("payout-1", "rep-1")


@pytest.mark.asyncio
async def test_wrong_payout_pin_is_saved_and_does_not_contact_paystack(monkeypatch):
    workflow, request, _, _, provider, _ = make_workflow()
    del workflow._verify_payout_pin
    monkeypatch.setattr(
        "app.services.payout_workflow_service.asyncio.to_thread",
        AsyncMock(return_value=False),
    )
    user = SimpleNamespace(
        role=approles.Rep,
        transaction_pin_hash="stored-hash",
        failed_pin_attempts=0,
        pin_locked_until=None,
    )
    workflow.user_repository.get_user_by_id = AsyncMock(return_value=user)
    request.pin = "1111"

    with pytest.raises(InvalidTransactionPinError):
        await workflow._verify_payout_pin("rep-1", request.pin)

    assert user.failed_pin_attempts == 1
    workflow.payout_service.session.commit.assert_awaited_once()
    provider.resolve_bank_account.assert_not_awaited()


@pytest.mark.asyncio
async def test_payout_pin_locks_after_five_wrong_attempts(monkeypatch):
    workflow, *_ = make_workflow()
    del workflow._verify_payout_pin
    monkeypatch.setattr(
        "app.services.payout_workflow_service.asyncio.to_thread",
        AsyncMock(return_value=False),
    )
    user = SimpleNamespace(
        role=approles.Rep,
        transaction_pin_hash="stored-hash",
        failed_pin_attempts=4,
        pin_locked_until=None,
    )
    workflow.user_repository.get_user_by_id = AsyncMock(return_value=user)

    with pytest.raises(InvalidTransactionPinError, match="incorrect"):
        await workflow._verify_payout_pin("rep-1", "1111")

    assert user.failed_pin_attempts == 5
    assert user.pin_locked_until is not None
    workflow.payout_service.session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_changed_account_name_stops_before_recipient_or_reservation():
    workflow, request, _, _, provider, payout_service = make_workflow(request=None)
    provider.resolve_bank_account.return_value = ResolvedBankAccount(
        "0123456789", "Different Account Owner", 1
    )

    with pytest.raises(PayoutConfirmationMismatchError):
        await workflow.request_payout("rep-1", request)

    provider.create_recipient.assert_not_awaited()
    payout_service.reserve_payout.assert_not_awaited()
    provider.initiate_transfer.assert_not_awaited()


@pytest.mark.asyncio
async def test_otp_response_is_kept_pending_for_admin_approval():
    workflow, request, response, _, provider, payout_service = make_workflow()
    provider.initiate_transfer.return_value = TransferInitiation(
        "cp_payout_12345678901234567890", "otp", "TRF_test", 2_500_000
    )

    await workflow.request_payout("rep-1", request)

    assert payout_service.record_provider_state.await_args.kwargs[
        "requires_admin_approval"
    ] is True


@pytest.mark.asyncio
async def test_definitive_provider_rejection_releases_rep_reservation():
    workflow, request, response, _, provider, payout_service = make_workflow()
    provider.initiate_transfer.side_effect = PaystackTransferRejectedError(
        "business transfer access denied", status_code=403
    )

    result = await workflow.request_payout("rep-1", request)

    assert result is response
    payout_service.reject_and_release.assert_awaited_once_with(
        payout_id="payout-1",
        idempotency_key="payout-test-key-1",
        failure_reason="business transfer access denied",
    )


@pytest.mark.asyncio
async def test_retry_after_unknown_outcome_does_not_dispatch_or_release():
    workflow, request, response, payout, provider, payout_service = make_workflow()
    payload_hash = workflow._request_hash(request)
    workflow.idempotency_repository.get = AsyncMock(
        return_value=SimpleNamespace(
            payload_hash=payload_hash,
            response_body={
                "payout_id": "payout-1",
                "provider_reference": "cp_payout_12345678901234567890",
                "mode": "exact_amount",
                "principal_kobo": 2_500_000,
                "transfer_fee_kobo": 2_500,
                "stamp_duty_kobo": 5_000,
                "total_debit_kobo": 2_507_500,
                "remaining_balance_kobo": 492_500,
                "recipient_name": "Adebayo Femi",
                "recipient_bank_name": "GTBank",
                "recipient_account_last4": "6789",
                "status": "outcome_unknown",
            },
        )
    )
    payout.status = payoutstatus.outcome_unknown
    workflow.payout_repository.claim_provider_dispatch = AsyncMock(return_value=None)
    provider.initiate_transfer.side_effect = PaystackTransferRejectedError(
        "duplicate or unavailable", status_code=409
    )

    result = await workflow.request_payout("rep-1", request)

    assert result is response
    provider.resolve_bank_account.assert_not_awaited()
    provider.create_recipient.assert_not_awaited()
    provider.initiate_transfer.assert_not_awaited()
    payout_service.reject_and_release.assert_not_awaited()
    payout_service.record_provider_state.assert_not_awaited()


@pytest.mark.asyncio
async def test_only_admin_can_finalize_transfer_otp():
    workflow, _, _, payout, provider, _ = make_workflow()
    payout.status = payoutstatus.pending
    payout.provider_transfer_code = "TRF_test"
    workflow.user_repository.get_user_by_id = AsyncMock(
        return_value=SimpleNamespace(role=approles.Rep)
    )

    with pytest.raises(Exception, match="Admin access required"):
        await workflow.finalize_otp("rep-1", "payout-1", "123456")

    provider.finalize_transfer.assert_not_awaited()


@pytest.mark.asyncio
async def test_reconcile_verifies_existing_transfer_and_settles_exact_match():
    workflow, _, _, payout, provider, payout_service = make_workflow()
    payout.status = payoutstatus.review_required
    workflow.user_repository.get_user_by_id = AsyncMock(
        return_value=SimpleNamespace(role=approles.Admin)
    )
    provider.verify_transfer.return_value = VerifiedTransfer(
        reference=payout.provider_reference,
        status="success",
        amount_kobo=payout.principal_kobo,
        fee_charged_kobo=payout.transfer_fee_kobo,
        transfer_code="TRF_verified",
        domain="live",
    )

    result = await workflow.reconcile_reviewed_payout("admin-1", payout.payout_id)

    provider.verify_transfer.assert_awaited_once_with(payout.provider_reference)
    payout_service.reconcile_verified_transfer.assert_awaited_once_with(
        payout_id=payout.payout_id,
        provider_status="success",
        transfer_code="TRF_verified",
    )
    payout_service.session.rollback.assert_awaited_once()
    assert result["result"] == "settled"


@pytest.mark.asyncio
async def test_reconcile_does_not_read_expired_payout_after_rollback():
    workflow, _, _, payout, provider, payout_service = make_workflow()
    payout.status = payoutstatus.review_required
    workflow.user_repository.get_user_by_id = AsyncMock(
        return_value=SimpleNamespace(role=approles.Admin)
    )

    class RollbackExpiredPayout:
        def __init__(self, wrapped):
            self.wrapped = wrapped
            self.expired = False

        def __getattr__(self, name):
            if name == "status" and self.expired:
                raise AssertionError("payout status was read after rollback")
            return getattr(self.wrapped, name)

    expired_payout = RollbackExpiredPayout(payout)
    workflow.payout_repository.get_by_id = AsyncMock(return_value=expired_payout)

    async def expire_payout_state():
        expired_payout.expired = True

    payout_service.session.rollback.side_effect = expire_payout_state
    provider.verify_transfer.return_value = VerifiedTransfer(
        reference=payout.provider_reference,
        status="success",
        amount_kobo=payout.principal_kobo - 1,
        fee_charged_kobo=payout.transfer_fee_kobo,
        transfer_code="TRF_verified",
        domain="live",
    )

    result = await workflow.reconcile_reviewed_payout("admin-1", payout.payout_id)

    assert result["status"] == "review_required"
    assert result["result"] == "amount_mismatch"


@pytest.mark.asyncio
async def test_reconcile_uses_balance_ledger_when_verify_fee_is_missing():
    workflow, _, _, payout, provider, payout_service = make_workflow()
    payout.status = payoutstatus.review_required
    workflow.user_repository.get_user_by_id = AsyncMock(
        return_value=SimpleNamespace(role=approles.Admin)
    )
    provider.verify_transfer.return_value = VerifiedTransfer(
        reference=payout.provider_reference,
        status="success",
        amount_kobo=payout.principal_kobo,
        fee_charged_kobo=None,
        transfer_code="TRF_verified",
        domain="live",
    )

    result = await workflow.reconcile_reviewed_payout("admin-1", payout.payout_id)

    assert result["result"] == "settled"
    provider.get_transfer_charges.assert_awaited_once_with(
        transfer_code="TRF_verified",
        from_datetime=payout.created_at,
    )
    payout_service.reconcile_verified_transfer.assert_awaited_once()


@pytest.mark.asyncio
async def test_reconcile_settles_live_transfer_after_separate_ten_naira_charge():
    workflow, _, _, payout, provider, payout_service = make_workflow()
    payout.status = payoutstatus.review_required
    payout.failure_reason = "provider_fee_pending"
    payout.principal_kobo = 30_000
    payout.transfer_fee_kobo = 1_000
    payout.stamp_duty_kobo = 0
    payout.total_debit_kobo = 31_000
    workflow.user_repository.get_user_by_id = AsyncMock(
        return_value=SimpleNamespace(role=approles.Admin)
    )
    provider.verify_transfer.return_value = VerifiedTransfer(
        reference=payout.provider_reference,
        status="success",
        amount_kobo=30_000,
        fee_charged_kobo=0,
        transfer_code="TRF_live_fixture",
        domain="live",
    )
    provider.get_transfer_charges.return_value = VerifiedTransferCharges(
        transfer_fee_kobo=1_000,
        stamp_duty_kobo=None,
    )

    result = await workflow.reconcile_reviewed_payout("admin-1", payout.payout_id)

    assert result["result"] == "settled"
    provider.get_transfer_charges.assert_awaited_once_with(
        transfer_code="TRF_live_fixture",
        from_datetime=payout.created_at,
    )
    payout_service.reconcile_verified_transfer.assert_awaited_once_with(
        payout_id=payout.payout_id,
        provider_status="success",
        transfer_code="TRF_live_fixture",
    )


@pytest.mark.asyncio
async def test_successful_payout_fee_check_clears_internal_flag_without_resettling():
    workflow, _, _, payout, provider, payout_service = make_workflow()
    payout.status = payoutstatus.succeeded
    payout.failure_reason = "provider_fee_pending"
    payout.provider_transfer_code = "TRF_live_fixture"
    workflow.payout_repository.get_by_id_for_update = AsyncMock(return_value=payout)
    payout_service.session.commit = AsyncMock()
    provider.verify_transfer.return_value = VerifiedTransfer(
        reference=payout.provider_reference,
        status="success",
        amount_kobo=payout.principal_kobo,
        fee_charged_kobo=0,
        transfer_code="TRF_live_fixture",
        domain="live",
    )
    provider.get_transfer_charges.return_value = VerifiedTransferCharges(
        transfer_fee_kobo=payout.transfer_fee_kobo,
        stamp_duty_kobo=payout.stamp_duty_kobo,
    )

    result = await workflow.reconcile_pending_provider_fee(payout.payout_id)

    assert result["status"] == payoutstatus.succeeded.value
    assert result["result"] == "fee_confirmed"
    assert payout.failure_reason is None
    payout_service.reconcile_verified_transfer.assert_not_awaited()
    payout_service.session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_successful_payout_stays_successful_while_fee_record_is_not_posted():
    workflow, _, _, payout, provider, payout_service = make_workflow()
    payout.status = payoutstatus.succeeded
    payout.failure_reason = "provider_fee_pending"
    payout.provider_transfer_code = "TRF_live_fixture"
    provider.verify_transfer.return_value = VerifiedTransfer(
        reference=payout.provider_reference,
        status="success",
        amount_kobo=payout.principal_kobo,
        fee_charged_kobo=0,
        transfer_code="TRF_live_fixture",
        domain="live",
    )
    provider.get_transfer_charges.return_value = VerifiedTransferCharges(
        transfer_fee_kobo=None,
        stamp_duty_kobo=None,
    )

    result = await workflow.reconcile_pending_provider_fee(payout.payout_id)

    assert result["status"] == payoutstatus.succeeded.value
    assert result["result"] == "fee_pending"
    assert payout.failure_reason == "provider_fee_pending"
    payout_service.reconcile_verified_transfer.assert_not_awaited()


@pytest.mark.asyncio
async def test_reconcile_keeps_payout_held_until_separate_fee_appears():
    workflow, _, _, payout, provider, payout_service = make_workflow()
    payout.status = payoutstatus.review_required
    payout.failure_reason = "provider_fee_pending"
    workflow.user_repository.get_user_by_id = AsyncMock(
        return_value=SimpleNamespace(role=approles.Admin)
    )
    provider.verify_transfer.return_value = VerifiedTransfer(
        reference=payout.provider_reference,
        status="success",
        amount_kobo=payout.principal_kobo,
        fee_charged_kobo=0,
        transfer_code="TRF_verified",
        domain="live",
    )
    provider.get_transfer_charges.return_value = VerifiedTransferCharges(
        transfer_fee_kobo=None,
        stamp_duty_kobo=None,
    )

    result = await workflow.reconcile_reviewed_payout("admin-1", payout.payout_id)

    assert result["result"] == "fee_pending"
    assert result["status"] == "review_required"
    payout_service.reconcile_verified_transfer.assert_not_awaited()


@pytest.mark.asyncio
async def test_reconcile_uses_balance_ledger_when_verify_fee_differs():
    workflow, _, _, payout, provider, payout_service = make_workflow()
    payout.status = payoutstatus.review_required
    workflow.user_repository.get_user_by_id = AsyncMock(
        return_value=SimpleNamespace(role=approles.Admin)
    )
    provider.verify_transfer.return_value = VerifiedTransfer(
        reference=payout.provider_reference,
        status="success",
        amount_kobo=payout.principal_kobo,
        fee_charged_kobo=payout.transfer_fee_kobo + 1,
        transfer_code="TRF_verified",
        domain="live",
    )

    result = await workflow.reconcile_reviewed_payout("admin-1", payout.payout_id)

    assert result["result"] == "settled"
    provider.get_transfer_charges.assert_awaited_once()
    payout_service.reconcile_verified_transfer.assert_awaited_once()


@pytest.mark.asyncio
async def test_test_domain_zero_fee_is_accepted_for_verified_test_transfer():
    workflow, _, _, payout, provider, payout_service = make_workflow()
    payout.status = payoutstatus.review_required
    workflow.user_repository.get_user_by_id = AsyncMock(
        return_value=SimpleNamespace(role=approles.Admin)
    )
    provider.verify_transfer.return_value = VerifiedTransfer(
        reference=payout.provider_reference,
        status="success",
        amount_kobo=payout.principal_kobo,
        fee_charged_kobo=0,
        transfer_code="TRF_test",
        domain="test",
    )

    result = await workflow.reconcile_reviewed_payout("admin-1", payout.payout_id)

    assert result["result"] == "settled"
    payout_service.reconcile_verified_transfer.assert_awaited_once_with(
        payout_id=payout.payout_id,
        provider_status="success",
        transfer_code="TRF_test",
    )
