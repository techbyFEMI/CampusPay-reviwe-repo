"""Coordinates bank verification, rep-fund reservation, and Paystack transfers."""

import asyncio
import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone

import bcrypt

from app.domain.payouts import InvalidPayoutQuoteError, quote_exact_amount, quote_withdraw_all
from app.models.enums import accounttype, approles, payoutmode, payoutstatus
from app.providers.paystack.transfers import (
    PaystackTransferOutcomeUnknownError,
    PaystackTransferRejectedError,
    PaystackTransfersClient,
)
from app.repositories.idempotency import IdempotencyRepository
from app.repositories.ledger import LedgerRepository
from app.repositories.payouts import PayoutRepository
from app.repositories.user import UserRepository
from app.schemas.payouts import (
    PayoutEstimateResponse,
    PayoutQuoteResponse,
    PayoutQuoteRequest,
    ReservePayoutRequest,
)
from app.services.errors import (
    AccessDeniedError,
    InsufficientRepProceedsError,
    InvalidTransactionPinError,
    PayoutConfirmationMismatchError,
    PayoutIdempotencyConflictError,
    PayoutNotFoundError,
    PayoutRequestInProgressError,
    UserNotFoundError,
)
from app.services.payout_service import PayoutService
from app.services.rep_proceeds_service import RepProceedsService


class PayoutWorkflowService:
    """Application workflow for payout quotes and one-rep bank transfers."""

    def __init__(
        self,
        payout_service: PayoutService,
        provider: PaystackTransfersClient,
        payout_repository: PayoutRepository,
        idempotency_repository: IdempotencyRepository,
        ledger_repository: LedgerRepository,
        user_repository: UserRepository,
    ):
        self.payout_service = payout_service
        self.provider = provider
        self.payout_repository = payout_repository
        self.idempotency_repository = idempotency_repository
        self.ledger_repository = ledger_repository
        self.user_repository = user_repository
        self.proceeds_service = RepProceedsService(
            payout_service.session, ledger_repository
        )

    async def list_banks(self):
        return await self.provider.list_banks()

    async def quote(
        self, rep_id: str, request: PayoutQuoteRequest
    ) -> PayoutEstimateResponse:
        await self._require_rep(rep_id)
        await self.proceeds_service.release_matured(rep_id)
        resolved = await self.provider.resolve_bank_account(
            account_number=request.recipient_account_number,
            bank_code=request.bank_code,
        )
        bank = next(
            (item for item in await self.provider.list_banks() if item.code == request.bank_code),
            None,
        )
        if bank is None:
            raise PayoutConfirmationMismatchError("Unsupported bank code.")
        quote = await self._make_quote(rep_id, request)
        return PayoutEstimateResponse(
            principal_kobo=quote.principal_kobo,
            transfer_fee_kobo=quote.transfer_fee_kobo,
            stamp_duty_kobo=quote.stamp_duty_kobo,
            total_debit_kobo=quote.total_debit_kobo,
            remaining_balance_kobo=quote.remaining_balance_kobo,
            recipient_name=resolved.account_name,
            recipient_bank_name=bank.name,
            recipient_account_last4=resolved.account_number[-4:],
        )

    async def request_payout(
        self, rep_id: str, request: ReservePayoutRequest
    ) -> PayoutQuoteResponse:
        await self._require_rep(rep_id)
        await self._verify_payout_pin(rep_id, request.pin)
        await self.proceeds_service.release_matured(rep_id)
        payload_hash = self._request_hash(request)
        cached = await self.idempotency_repository.get(rep_id, request.idempotency_key)
        if cached is not None and cached.payload_hash != payload_hash:
            raise PayoutIdempotencyConflictError(
                "Idempotency key was used for another payout request."
            )
        if (
            cached is not None
            and cached.response_body.get("workflow_state") == "processing"
        ):
            # Let the atomic claim call below decide whether this preparation
            # is still active or old enough to recover after a crashed worker.
            cached = None
        if cached is not None:
            payout_id = cached.response_body.get("payout_id")
            payout = (
                await self.payout_repository.get_by_id(payout_id)
                if isinstance(payout_id, str)
                else None
            )
            if payout is None:
                raise PayoutNotFoundError("Payout record for this request was not found.")
            if payout.status not in {payoutstatus.reserved, payoutstatus.outcome_unknown}:
                response = PayoutQuoteResponse.model_validate(cached.response_body)
                response.status = payout.status.value
                cached.response_body = response.model_dump(mode="json")
                await self.payout_service.session.commit()
                return response
        else:
            claim_token = str(uuid.uuid4())
            claimed = await self.idempotency_repository.claim_payout_request(
                rep_id,
                request.idempotency_key,
                payload_hash,
                claim_token,
            )
            if not claimed:
                current = await self.idempotency_repository.get(
                    rep_id, request.idempotency_key
                )
                if current is None:
                    raise PayoutRequestInProgressError(
                        "This payout request is already being prepared. Retry with the same key shortly."
                    )
                if current.payload_hash != payload_hash:
                    raise PayoutIdempotencyConflictError(
                        "Idempotency key was used for another payout request."
                    )
                if current.response_body.get("workflow_state") == "processing":
                    raise PayoutRequestInProgressError(
                        "This payout request is already being prepared. Retry with the same key shortly."
                    )
                current_payout_id = current.response_body.get("payout_id")
                if not isinstance(current_payout_id, str):
                    raise PayoutRequestInProgressError(
                        "This payout request is already being prepared. Retry with the same key shortly."
                    )
                current_payout = await self.payout_repository.get_by_id(
                    current_payout_id
                )
                if current_payout is None:
                    raise PayoutNotFoundError(
                        "Payout record for this request was not found."
                    )
                current_response = PayoutQuoteResponse.model_validate(
                    current.response_body
                )
                current_response.status = current_payout.status.value
                return current_response

            try:
                resolved = await self.provider.resolve_bank_account(
                    account_number=request.recipient_account_number,
                    bank_code=request.bank_code,
                )
                if self._normalize_name(resolved.account_name) != self._normalize_name(
                    request.confirmed_account_name
                ):
                    raise PayoutConfirmationMismatchError(
                        "The account name changed. Review and confirm the new payout quote."
                    )
                bank = next(
                    (
                        item
                        for item in await self.provider.list_banks()
                        if item.code == request.bank_code
                    ),
                    None,
                )
                if bank is None:
                    raise PayoutConfirmationMismatchError("Unsupported bank code.")
                quote = await self._make_quote(rep_id, request)
                if quote.total_debit_kobo != request.confirmed_total_debit_kobo:
                    raise PayoutConfirmationMismatchError(
                        "The payout cost changed. Review a fresh quote before confirming."
                    )
                recipient = await self.provider.create_recipient(
                    name=resolved.account_name,
                    account_number=resolved.account_number,
                    bank_code=request.bank_code,
                )
                response = await self.payout_service.reserve_payout(
                    rep_id=rep_id,
                    mode=request.mode,
                    amount_kobo=request.amount_kobo,
                    recipient_code=recipient.recipient_code,
                    recipient_name=resolved.account_name,
                    recipient_bank_name=bank.name,
                    recipient_account_last4=resolved.account_number[-4:],
                    idempotency_key=request.idempotency_key,
                    idempotency_payload_hash=payload_hash,
                    idempotency_claim_token=claim_token,
                    expected_total_debit_kobo=request.confirmed_total_debit_kobo,
                )
                payout = await self.payout_repository.get_by_id(response.payout_id)
                if payout is None:
                    raise PayoutNotFoundError(
                        "Payout record was not found after reservation."
                    )
                if payout.status not in {
                    payoutstatus.reserved,
                    payoutstatus.outcome_unknown,
                }:
                    return response
            except BaseException:
                await self.payout_service.session.rollback()
                await self.idempotency_repository.release_payout_request_claim(
                    rep_id, request.idempotency_key, claim_token
                )
                raise

        # Claim dispatch in its own committed compare-and-set before calling
        # Paystack. A row lock around the network request is not sufficient:
        # competing requests can have open transactions from the reservation
        # path and can deadlock while both attempt to record the provider result.
        payout_id = payout.payout_id
        payout = await self.payout_repository.claim_provider_dispatch(payout_id)
        if payout is None:
            return await self.payout_service.get_payout_for_rep(
                payout_id, rep_id
            )

        try:
            initiation = await self.provider.initiate_transfer(
                amount_kobo=payout.principal_kobo,
                recipient_code=payout.recipient_code,
                reference=payout.provider_reference,
                reason="CampusPay course representative payout",
            )
        except PaystackTransferRejectedError as exc:
            return await self.payout_service.reject_and_release(
                payout_id=payout.payout_id,
                idempotency_key=request.idempotency_key,
                failure_reason=str(exc),
            )
        except PaystackTransferOutcomeUnknownError:
            return await self.payout_service.record_provider_state(
                payout_id=payout.payout_id,
                idempotency_key=request.idempotency_key,
                status=payoutstatus.outcome_unknown,
                failure_reason="provider_outcome_unknown",
            )

        return await self.payout_service.record_provider_state(
            payout_id=payout.payout_id,
            idempotency_key=request.idempotency_key,
            status=payoutstatus.pending,
            transfer_code=initiation.transfer_code,
            requires_admin_approval=initiation.status == "otp",
        )

    async def payout_balance(self, rep_id: str) -> dict:
        await self._require_rep(rep_id)
        return await self.proceeds_service.balance(rep_id)

    async def _verify_payout_pin(self, rep_id: str, pin: str) -> None:
        user = await self.user_repository.get_user_by_id(rep_id, for_update=True)
        if user is None:
            raise UserNotFoundError("Rep profile not found.")
        now = datetime.now(timezone.utc)
        if user.pin_locked_until and user.pin_locked_until > now:
            raise InvalidTransactionPinError(
                "Too many incorrect PIN attempts. Try again in 15 minutes."
            )
        if not user.transaction_pin_hash:
            raise InvalidTransactionPinError(
                "Set your payout PIN in Profile before requesting a payout."
            )

        matches = await asyncio.to_thread(
            bcrypt.checkpw, pin.encode(), user.transaction_pin_hash.encode()
        )
        if not matches:
            user.failed_pin_attempts = (user.failed_pin_attempts or 0) + 1
            if user.failed_pin_attempts >= 5:
                user.pin_locked_until = now + timedelta(minutes=15)
            await self.payout_service.session.commit()
            raise InvalidTransactionPinError(
                "That PIN is incorrect. Check it and try again."
            )

        user.failed_pin_attempts = 0
        user.pin_locked_until = None
        await self.payout_service.session.commit()

    async def finalize_otp(self, admin_id: str, payout_id: str, otp: str):
        admin = await self.user_repository.get_user_by_id(admin_id)
        if admin is None:
            raise UserNotFoundError("Admin profile not found.")
        if admin.role != approles.Admin:
            raise AccessDeniedError("Admin access required.")
        payout = await self.payout_repository.get_by_id(payout_id)
        if payout is None:
            raise PayoutNotFoundError("Payout not found.")
        if payout.status != payoutstatus.pending or not payout.provider_transfer_code:
            raise PayoutConfirmationMismatchError(
                "This payout is not waiting for Paystack OTP approval."
            )
        result = await self.provider.finalize_transfer(
            transfer_code=payout.provider_transfer_code, otp=otp
        )
        return {"payout_id": payout_id, "status": result.status}

    async def reconcile_reviewed_payout(self, admin_id: str, payout_id: str):
        """Admin-triggered reconciliation for an existing payout."""
        admin = await self.user_repository.get_user_by_id(admin_id)
        if admin is None:
            raise UserNotFoundError("Admin profile not found.")
        if admin.role != approles.Admin:
            raise AccessDeniedError("Admin access required.")

        return await self._reconcile_reviewed_payout(payout_id)

    async def reconcile_pending_provider_fee(self, payout_id: str):
        """Worker entry point for fee checks after confirmed successful transfers."""
        payout = await self.payout_repository.get_by_id(payout_id)
        legacy_fee_mismatch = (
            payout is not None
            and payout.status == payoutstatus.review_required
            and payout.failure_reason
            == "provider_amount_or_transfer_fee_mismatch_or_missing"
        )
        if payout is None or (
            payout.failure_reason != "provider_fee_pending" and not legacy_fee_mismatch
        ):
            return {"payout_id": payout_id, "result": "not_pending_fee_check"}
        if payout.status not in {payoutstatus.review_required, payoutstatus.succeeded}:
            return {"payout_id": payout_id, "result": "not_reconcilable"}
        return await self._reconcile_reviewed_payout(payout_id)

    async def _reconcile_reviewed_payout(self, payout_id: str):

        payout = await self.payout_repository.get_by_id(payout_id)
        if payout is None:
            raise PayoutNotFoundError("Payout not found.")
        initial_status = payout.status.value
        fee_check_after_success = (
            payout.status == payoutstatus.succeeded
            and payout.failure_reason == "provider_fee_pending"
        )
        if payout.status != payoutstatus.review_required and not fee_check_after_success:
            return {
                "payout_id": payout_id,
                "status": payout.status.value,
                "result": "not_in_review",
            }

        # End the read transaction before making the provider request. The
        # service reacquires a row lock after verification before changing money.
        reference = payout.provider_reference
        expected_amount = payout.principal_kobo
        expected_fee = payout.transfer_fee_kobo
        expected_stamp_duty = payout.stamp_duty_kobo
        transfer_code_hint = payout.provider_transfer_code
        created_at = payout.created_at
        await self.payout_service.session.rollback()
        verified = await self.provider.verify_transfer(reference)

        if verified.status == "success":
            if verified.amount_kobo != expected_amount:
                return {
                    "payout_id": payout_id,
                    "status": initial_status,
                    "result": "amount_mismatch",
                    "verified_amount_kobo": verified.amount_kobo,
                    "verified_fee_kobo": verified.fee_charged_kobo,
                }
            test_transfer_has_no_fee = (
                verified.domain == "test" and verified.fee_charged_kobo == 0
            )
            transfer_code = verified.transfer_code or transfer_code_hint
            fee_confirmed = verified.fee_charged_kobo == expected_fee
            duty_confirmed = expected_stamp_duty == 0

            # The transfer success object's fee field is not always the final
            # balance debit. Paystack may post transfer charges separately in
            # the balance ledger after transfer.success.
            if verified.domain == "live":
                if not transfer_code:
                    return {
                        "payout_id": payout_id,
                        "status": initial_status,
                        "result": "fee_pending",
                        "verified_amount_kobo": verified.amount_kobo,
                        "verified_fee_kobo": verified.fee_charged_kobo,
                    }
                charges = await self.provider.get_transfer_charges(
                    transfer_code=transfer_code,
                    from_datetime=created_at,
                )
                fee_confirmed = charges.transfer_fee_kobo == expected_fee
                duty_confirmed = (
                    charges.stamp_duty_kobo == expected_stamp_duty
                    if expected_stamp_duty > 0
                    else charges.stamp_duty_kobo in (None, 0)
                )
                if not fee_confirmed or not duty_confirmed:
                    result = (
                        "fee_pending"
                        if charges.transfer_fee_kobo is None
                        or (expected_stamp_duty > 0 and charges.stamp_duty_kobo is None)
                        else "fee_mismatch"
                    )
                    return {
                        "payout_id": payout_id,
                        "status": initial_status,
                        "result": result,
                        "verified_amount_kobo": verified.amount_kobo,
                        "verified_fee_kobo": charges.transfer_fee_kobo,
                        "verified_stamp_duty_kobo": charges.stamp_duty_kobo,
                    }
            elif not fee_confirmed and not test_transfer_has_no_fee:
                return {
                    "payout_id": payout_id,
                    "status": initial_status,
                    "result": "fee_mismatch",
                    "verified_amount_kobo": verified.amount_kobo,
                    "verified_fee_kobo": verified.fee_charged_kobo,
                }

            if fee_check_after_success:
                locked = await self.payout_repository.get_by_id_for_update(payout_id)
                if (
                    locked is not None
                    and locked.status == payoutstatus.succeeded
                    and locked.failure_reason == "provider_fee_pending"
                ):
                    locked.failure_reason = None
                    locked.provider_transfer_code = transfer_code or locked.provider_transfer_code
                    await self.payout_service.session.commit()
                return {
                    "payout_id": payout_id,
                    "status": payoutstatus.succeeded.value,
                    "result": "fee_confirmed",
                    "verified_amount_kobo": verified.amount_kobo,
                    "verified_fee_kobo": verified.fee_charged_kobo,
                    "verified_stamp_duty_kobo": (
                        expected_stamp_duty if verified.domain == "test" else None
                    ),
                }

        if fee_check_after_success and verified.status != "success":
            return {
                "payout_id": payout_id,
                "status": payoutstatus.succeeded.value,
                "result": "fee_check_unconfirmed",
                "verified_amount_kobo": verified.amount_kobo,
                "verified_fee_kobo": verified.fee_charged_kobo,
            }

        if verified.status == "failed" and verified.amount_kobo != expected_amount:
            return {
                "payout_id": payout_id,
                "status": "review_required",
                "result": "amount_mismatch",
                "verified_amount_kobo": verified.amount_kobo,
                "verified_fee_kobo": verified.fee_charged_kobo,
            }

        status = await self.payout_service.reconcile_verified_transfer(
            payout_id=payout_id,
            provider_status=verified.status,
            transfer_code=verified.transfer_code or transfer_code_hint,
        )
        return {
            "payout_id": payout_id,
            "status": status,
            "result": (
                "settled" if status == payoutstatus.succeeded.value
                else "released" if status == payoutstatus.failed.value
                else "still_pending" if verified.status == "pending"
                else "reversed_review"
            ),
            "verified_amount_kobo": verified.amount_kobo,
            "verified_fee_kobo": verified.fee_charged_kobo,
            "verified_stamp_duty_kobo": (
                expected_stamp_duty if verified.domain == "test" else None
            ),
        }

    async def _make_quote(self, rep_id: str, request: PayoutQuoteRequest):
        account = await self.ledger_repository.get_user_account(
            accounttype.rep_available, rep_id
        )
        available = account.balance_kobo if account is not None else 0
        try:
            if request.mode == payoutmode.exact_amount:
                return quote_exact_amount(request.amount_kobo, available)
            return quote_withdraw_all(available)
        except InvalidPayoutQuoteError as exc:
            raise InsufficientRepProceedsError(str(exc)) from exc

    async def _require_rep(self, rep_id: str):
        user = await self.user_repository.get_user_by_id(rep_id)
        if user is None:
            raise UserNotFoundError("Rep profile not found.")
        if user.role not in {approles.Rep, approles.Admin}:
            raise AccessDeniedError("Representative access required.")
        return user

    @staticmethod
    def _request_hash(request: ReservePayoutRequest) -> str:
        payload = {
            "mode": request.mode.value,
            "amount_kobo": request.amount_kobo,
            "bank_code": request.bank_code,
            "recipient_account_number": request.recipient_account_number,
            "confirmed_account_name": PayoutWorkflowService._normalize_name(
                request.confirmed_account_name
            ),
            "confirmed_total_debit_kobo": request.confirmed_total_debit_kobo,
        }
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(encoded.encode()).hexdigest()

    @staticmethod
    def _normalize_name(name: str) -> str:
        return " ".join(name.split()).casefold()
