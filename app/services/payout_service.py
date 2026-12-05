"""Rep-owned payout quoting and ledger reservation."""

import hashlib
import json
import uuid
from datetime import datetime, timezone

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.ledger import JournalDraft, LedgerLineDraft
from app.domain.payouts import (
    InvalidPayoutQuoteError,
    quote_exact_amount,
    quote_withdraw_all,
)
from app.models.enums import accounttype, approles, entrytype, payoutmode, payoutstatus
from app.models.idempotency import IdempotencyKey
from app.models.ledger import LedgerAccount
from app.models.payout import RepPayout
from app.repositories.idempotency import IdempotencyRepository
from app.repositories.ledger import LedgerRepository
from app.repositories.payouts import PayoutRepository
from app.repositories.user import UserRepository
from app.schemas.payouts import PayoutQuoteResponse
from app.services.errors import (
    AccessDeniedError,
    InsufficientRepProceedsError,
    PayoutIdempotencyConflictError,
    PayoutNotFoundError,
    PayoutRequestInProgressError,
    UserNotFoundError,
)
from app.services.ledger_service import InsufficientLedgerBalanceError, LedgerService
from app.services.notification_service import NotificationService


class PayoutService:
    def __init__(
        self,
        session: AsyncSession,
        payout_repository: PayoutRepository,
        idempotency_repository: IdempotencyRepository,
        ledger_repository: LedgerRepository,
        user_repository: UserRepository,
    ):
        self.session = session
        self.payout_repository = payout_repository
        self.idempotency_repository = idempotency_repository
        self.ledger_repository = ledger_repository
        self.user_repository = user_repository
        self.ledger_service = LedgerService(ledger_repository)
        self.notification_service = NotificationService(session)

    async def reconcile_verified_transfer(
        self,
        *,
        payout_id: str,
        provider_status: str,
        transfer_code: str | None,
    ) -> str:
        """Apply a conclusive, independently verified result to a held payout.

        The caller must verify the provider reference, amount, and fee before
        invoking this method. The payout row lock and deterministic journal
        references make repeated reconciliation requests idempotent.
        """
        payout = await self.payout_repository.get_by_id_for_update(payout_id)
        if payout is None:
            raise PayoutNotFoundError("Payout not found.")
        if payout.status in {payoutstatus.succeeded, payoutstatus.failed}:
            return payout.status.value
        if payout.status != payoutstatus.review_required:
            return payout.status.value

        if provider_status == "success":
            external = await self.ledger_repository.get_system_account(
                accounttype.external_paystack, for_update=True
            )
            if external is None:
                raise RuntimeError("The Paystack clearing ledger account is missing.")
            journal_reference = f"payout:{payout.payout_id}:settle"
            await self.ledger_service.post(
                JournalDraft(
                    reference=journal_reference,
                    reason="rep_payout_succeeded",
                    lines=(
                        LedgerLineDraft(
                            account_id=payout.in_progress_account_id,
                            entry_type=entrytype.debit,
                            amount_kobo=payout.total_debit_kobo,
                        ),
                        LedgerLineDraft(
                            account_id=external.account_id,
                            entry_type=entrytype.credit,
                            amount_kobo=payout.total_debit_kobo,
                        ),
                    )
                )
            )
            payout.status = payoutstatus.succeeded
            payout.provider_dispatch_state = "complete"
            payout.failure_reason = None
            payout.provider_transfer_code = transfer_code or payout.provider_transfer_code
            payout.resolved_at = datetime.now(timezone.utc)
            self.notification_service.create(
                recipient_user_id=payout.rep_id,
                event_key=f"payout:{payout.payout_id}:succeeded",
                event_type="payout.completed",
                title="Payout completed",
                body="Your payout was completed successfully.",
                data={
                    "payout_id": payout.payout_id,
                    "amount_kobo": payout.principal_kobo,
                    "target_path": "/rep/payouts",
                },
            )
        elif provider_status == "failed":
            await self.ledger_service.post(
                JournalDraft(
                    reference=f"payout:{payout.payout_id}:release",
                    reason="rep_payout_failed_release",
                    lines=(
                        LedgerLineDraft(
                            account_id=payout.in_progress_account_id,
                            entry_type=entrytype.debit,
                            amount_kobo=payout.total_debit_kobo,
                        ),
                        LedgerLineDraft(
                            account_id=payout.available_account_id,
                            entry_type=entrytype.credit,
                            amount_kobo=payout.total_debit_kobo,
                        ),
                    ),
                )
            )
            payout.status = payoutstatus.failed
            payout.provider_dispatch_state = "complete"
            payout.failure_reason = "provider_confirmed_transfer_failure"
            payout.provider_transfer_code = transfer_code or payout.provider_transfer_code
            payout.resolved_at = datetime.now(timezone.utc)
            self.notification_service.create(
                recipient_user_id=payout.rep_id,
                event_key=f"payout:{payout.payout_id}:failed",
                event_type="payout.failed",
                title="Payout failed",
                body="Your payout failed. The reserved amount has been returned to your available proceeds.",
                data={"payout_id": payout.payout_id, "target_path": "/rep/payouts"},
            )
        else:
            return payout.status.value

        await self.session.commit()
        return payout.status.value

    async def reserve_payout(
        self,
        *,
        rep_id: str,
        mode: payoutmode,
        amount_kobo: int | None,
        recipient_code: str,
        recipient_name: str,
        recipient_bank_name: str,
        recipient_account_last4: str,
        idempotency_key: str,
        idempotency_payload_hash: str | None = None,
        idempotency_claim_token: str | None = None,
        expected_total_debit_kobo: int | None = None,
    ) -> PayoutQuoteResponse:
        rep = await self.user_repository.get_user_by_id(rep_id, for_update=True)
        if rep is None:
            raise UserNotFoundError("Rep profile not found.")
        if rep.role not in (approles.Rep, approles.Admin):
            raise AccessDeniedError("Representative access required.")

        payload_hash = idempotency_payload_hash or self._payload_hash(
            mode,
            amount_kobo,
            recipient_code,
            recipient_name,
            recipient_bank_name,
            recipient_account_last4,
        )
        cached = await self.idempotency_repository.get(rep_id, idempotency_key)
        if cached is not None:
            is_owned_claim = (
                idempotency_claim_token is not None
                and cached.payload_hash == payload_hash
                and cached.response_body.get("workflow_state") == "processing"
                and cached.response_body.get("claim_token")
                == idempotency_claim_token
            )
            if not is_owned_claim:
                return self._validate_replay(cached, payload_hash)
        elif idempotency_claim_token is not None:
            raise PayoutRequestInProgressError(
                "The payout request claim expired or was replaced. Retry with the same key."
            )

        available = await self._get_or_create_account(
            accounttype.rep_available, rep_id
        )
        in_progress = await self._get_or_create_account(
            accounttype.rep_payout_in_progress, rep_id
        )
        try:
            if mode == payoutmode.exact_amount:
                if amount_kobo is None:
                    raise InvalidPayoutQuoteError(
                        "amount_kobo is required for an exact-amount payout."
                    )
                quote = quote_exact_amount(amount_kobo, available.balance_kobo)
            elif mode == payoutmode.withdraw_all:
                if amount_kobo is not None:
                    raise InvalidPayoutQuoteError(
                        "amount_kobo must be omitted when withdrawing all proceeds."
                    )
                quote = quote_withdraw_all(available.balance_kobo)
            else:
                raise InvalidPayoutQuoteError("Unsupported payout mode.")
        except InvalidPayoutQuoteError as exc:
            raise InsufficientRepProceedsError(str(exc)) from exc
        if (
            expected_total_debit_kobo is not None
            and quote.total_debit_kobo != expected_total_debit_kobo
        ):
            raise InsufficientRepProceedsError(
                "The payout quote changed. Review a fresh quote before confirming."
            )

        payout_id = str(uuid.uuid4())
        reference = f"cp_payout_{payout_id.replace('-', '')}"
        payout = RepPayout(
            payout_id=payout_id,
            rep_id=rep_id,
            available_account_id=available.account_id,
            in_progress_account_id=in_progress.account_id,
            provider_reference=reference,
            recipient_code=recipient_code,
            recipient_name=recipient_name,
            recipient_bank_name=recipient_bank_name,
            recipient_account_last4=recipient_account_last4,
            mode=mode,
            principal_kobo=quote.principal_kobo,
            transfer_fee_kobo=quote.transfer_fee_kobo,
            stamp_duty_kobo=quote.stamp_duty_kobo,
            total_debit_kobo=quote.total_debit_kobo,
            status=payoutstatus.reserved,
        )
        self.payout_repository.add(payout)
        await self.session.flush()

        try:
            await self.ledger_service.post(
                JournalDraft(
                    reference=f"payout:{payout_id}:reserve",
                    reason="reserve_rep_payout",
                    lines=(
                        LedgerLineDraft(
                            account_id=available.account_id,
                            entry_type=entrytype.debit,
                            amount_kobo=quote.total_debit_kobo,
                        ),
                        LedgerLineDraft(
                            account_id=in_progress.account_id,
                            entry_type=entrytype.credit,
                            amount_kobo=quote.total_debit_kobo,
                        ),
                    ),
                )
            )
        except InsufficientLedgerBalanceError as exc:
            raise InsufficientRepProceedsError(
                "Available rep proceeds changed; request a fresh payout quote."
            ) from exc

        response = self._response(payout, quote.remaining_balance_kobo)
        if cached is not None and idempotency_claim_token is not None:
            cached.response_body = response.model_dump(mode="json")
            cached.response_status = 201
        else:
            self.idempotency_repository.add(
                IdempotencyKey(
                    caller_user_id=rep_id,
                    idempotency_key=idempotency_key,
                    payload_hash=payload_hash,
                    response_body=response.model_dump(mode="json"),
                    response_status=201,
                )
            )
        try:
            await self.session.commit()
        except IntegrityError:
            await self.session.rollback()
            replay = await self.idempotency_repository.get(rep_id, idempotency_key)
            if replay is None:
                raise
            return self._validate_replay(replay, payload_hash)
        return response

    async def get_payout_for_rep(self, payout_id: str, rep_id: str) -> PayoutQuoteResponse:
        rep = await self.user_repository.get_user_by_id(rep_id)
        if rep is None:
            raise UserNotFoundError("Rep profile not found.")
        if rep.role not in (approles.Rep, approles.Admin):
            raise AccessDeniedError("Representative access required.")
        payout = await self.payout_repository.get_for_rep(payout_id, rep_id)
        if payout is None:
            raise PayoutNotFoundError("Payout not found.")
        available = await self.ledger_repository.get_user_account(
            accounttype.rep_available, rep_id
        )
        return self._response(payout, available.balance_kobo if available else 0)

    async def record_provider_state(
        self,
        *,
        payout_id: str,
        idempotency_key: str,
        status: payoutstatus,
        transfer_code: str | None = None,
        failure_reason: str | None = None,
        requires_admin_approval: bool = False,
    ) -> PayoutQuoteResponse:
        payout = await self.payout_repository.get_by_id_for_update(payout_id)
        if payout is None:
            raise PayoutNotFoundError("Payout not found.")
        if payout.status in {
            payoutstatus.succeeded,
            payoutstatus.failed,
            payoutstatus.review_required,
            payoutstatus.reversed,
        }:
            payout.provider_dispatch_state = "complete"
            available = await self.ledger_repository.get_user_account(
                accounttype.rep_available, payout.rep_id
            )
            response = self._response(
                payout, available.balance_kobo if available else 0
            )
            idem = await self.idempotency_repository.get(
                payout.rep_id, idempotency_key
            )
            if idem is not None:
                prior = PayoutQuoteResponse.model_validate(idem.response_body)
                prior.status = response.status
                idem.response_body = prior.model_dump(mode="json")
            await self.session.commit()
            return response
        payout.status = status
        payout.provider_dispatch_state = (
            "uncertain" if status == payoutstatus.outcome_unknown
            else "accepted" if status == payoutstatus.pending
            else "complete"
        )
        if transfer_code:
            payout.provider_transfer_code = transfer_code
        payout.failure_reason = failure_reason
        if status == payoutstatus.pending:
            self.notification_service.create(
                recipient_user_id=payout.rep_id,
                event_key=f"payout:{payout.payout_id}:submitted",
                event_type="payout.submitted",
                title="Payout submitted",
                body="Your payout request is being processed.",
                data={
                    "payout_id": payout.payout_id,
                    "amount_kobo": payout.principal_kobo,
                    "target_path": "/rep/payouts",
                },
            )
        await self.session.flush()
        available = await self.ledger_repository.get_user_account(
            accounttype.rep_available, payout.rep_id
        )
        response = self._response(payout, available.balance_kobo if available else 0)
        response.requires_admin_approval = requires_admin_approval
        idem = await self.idempotency_repository.get(payout.rep_id, idempotency_key)
        if idem is not None:
            idem.response_body = response.model_dump(mode="json")
            idem.response_status = 201
        await self.session.commit()
        return response

    async def reject_and_release(
        self,
        *,
        payout_id: str,
        idempotency_key: str,
        failure_reason: str,
    ) -> PayoutQuoteResponse:
        payout = await self.payout_repository.get_by_id_for_update(payout_id)
        if payout is None:
            raise PayoutNotFoundError("Payout not found.")
        if payout.status not in {payoutstatus.reserved, payoutstatus.outcome_unknown}:
            return await self.get_payout_for_rep(payout_id, payout.rep_id)
        await self.ledger_service.post(
            JournalDraft(
                reference=f"payout:{payout_id}:release",
                reason="rep_payout_provider_rejected",
                lines=(
                    LedgerLineDraft(
                        account_id=payout.in_progress_account_id,
                        entry_type=entrytype.debit,
                        amount_kobo=payout.total_debit_kobo,
                    ),
                    LedgerLineDraft(
                        account_id=payout.available_account_id,
                        entry_type=entrytype.credit,
                        amount_kobo=payout.total_debit_kobo,
                    ),
                ),
            )
        )
        payout.status = payoutstatus.failed
        payout.provider_dispatch_state = "complete"
        payout.failure_reason = failure_reason[:200]
        payout.resolved_at = datetime.now(timezone.utc)
        self.notification_service.create(
            recipient_user_id=payout.rep_id,
            event_key=f"payout:{payout.payout_id}:failed",
            event_type="payout.failed",
            title="Payout failed",
            body="Your payout failed. The reserved amount has been returned to your available proceeds.",
            data={"payout_id": payout.payout_id, "target_path": "/rep/payouts"},
        )
        available = await self.ledger_repository.get_user_account(
            accounttype.rep_available, payout.rep_id
        )
        response = self._response(payout, available.balance_kobo if available else 0)
        idem = await self.idempotency_repository.get(payout.rep_id, idempotency_key)
        if idem is not None:
            idem.response_body = response.model_dump(mode="json")
        await self.session.commit()
        return response

    async def _get_or_create_account(
        self, account_type: accounttype, rep_id: str
    ) -> LedgerAccount:
        account = await self.ledger_repository.get_user_account(
            account_type, rep_id, for_update=True
        )
        if account is not None:
            return account
        account = LedgerAccount(
            account_type=account_type,
            user_id=rep_id,
            balance_kobo=0,
            currency="NGN",
        )
        self.ledger_repository.add_account(account)
        await self.session.flush()
        return account

    @staticmethod
    def _payload_hash(
        mode: payoutmode,
        amount_kobo: int | None,
        recipient_code: str,
        recipient_name: str,
        recipient_bank_name: str,
        recipient_account_last4: str,
    ) -> str:
        payload = {
            "mode": mode.value,
            "amount_kobo": amount_kobo,
            "recipient_code": recipient_code,
            "recipient_name": recipient_name.strip(),
            "recipient_bank_name": recipient_bank_name.strip(),
            "recipient_account_last4": recipient_account_last4,
        }
        serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(serialized.encode()).hexdigest()

    @staticmethod
    def _validate_replay(cached, payload_hash: str) -> PayoutQuoteResponse:
        if cached.payload_hash != payload_hash:
            raise PayoutIdempotencyConflictError(
                "Idempotency key was used for another payout request."
            )
        return PayoutQuoteResponse.model_validate(cached.response_body)

    @staticmethod
    def _response(payout: RepPayout, remaining_balance_kobo: int):
        return PayoutQuoteResponse(
            payout_id=payout.payout_id,
            provider_reference=payout.provider_reference,
            mode=payout.mode,
            principal_kobo=payout.principal_kobo,
            transfer_fee_kobo=payout.transfer_fee_kobo,
            stamp_duty_kobo=payout.stamp_duty_kobo,
            total_debit_kobo=payout.total_debit_kobo,
            remaining_balance_kobo=remaining_balance_kobo,
            recipient_name=payout.recipient_name,
            recipient_bank_name=payout.recipient_bank_name,
            recipient_account_last4=payout.recipient_account_last4,
            status=payout.status.value,
            failure_reason=payout.failure_reason,
        )
