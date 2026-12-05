import hashlib
import logging
from datetime import datetime, timezone

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import (
    accounttype,
    entrytype,
    dva_provisioning_status,
    hookstate,
    payoutstatus,
)
from app.domain.ledger import JournalDraft, LedgerLineDraft
from app.models.ledger import Journal, JournalEntry, LedgerAccount
from app.models.webhooks import webhook_events
from app.repositories.webhooks import WebhookRepository
from app.services.errors import InvalidWebhookEventError
from app.repositories.ledger import LedgerRepository
from app.services.ledger_service import LedgerService
from app.services.notification_service import NotificationService
from app.providers.paystack.transactions import PaystackTransactionsClient


logger = logging.getLogger(__name__)


class PaystackWebhookService:
    def __init__(
        self,
        session: AsyncSession,
        repository: WebhookRepository,
        transaction_client: PaystackTransactionsClient | None = None,
    ):
        self.session = session
        self.repository = repository
        self.transaction_client = transaction_client
        self.ledger_service = LedgerService(LedgerRepository(session))
        self.notification_service = NotificationService(session)

    async def process_event(self, payload: dict, raw_body: bytes) -> bool:
        event_type = payload.get("event", "unknown")
        data = payload.get("data") or {}
        event_reference = str(
            data.get("reference")
            or data.get("id")
            or hashlib.sha256(raw_body).hexdigest()
        )
        event_id = f"{event_type}:{event_reference}"
        self.repository.add_event(
            webhook_events(
                event_id=event_id,
                provider="paystack",
                event_type=event_type,
                status=hookstate.processed,
                raw_payload=payload,
            )
        )

        try:
            if event_type == "charge.success":
                await self._process_wallet_funding(event_reference, data)
            elif event_type == "dedicatedaccount.assign.success":
                await self._process_dva_assignment_success(data)
            elif event_type == "dedicatedaccount.assign.failed":
                await self._process_dva_assignment_failure(data)
            elif event_type in {"transfer.success", "transfer.failed", "transfer.reversed"}:
                await self._process_transfer_result(event_type, data)
            await self.repository.commit()
            return False
        except IntegrityError:
            await self.repository.rollback()
            return True
        except Exception:
            await self.repository.rollback()
            raise

    async def _get_dva_assignment_account(self, data: dict):
        customer = data.get("customer") or {}
        customer_code = customer.get("customer_code") or data.get("customer_code")
        account = (
            await self.repository.get_dva_by_customer_code(
                customer_code, for_update=True
            )
            if customer_code
            else None
        )
        email = customer.get("email") or data.get("email")
        if account is None and isinstance(email, str) and email.strip():
            account = await self.repository.get_dva_by_email_for_update(
                email.strip().lower()
            )
        return account

    async def _process_dva_assignment_success(self, data: dict) -> None:
        account = await self._get_dva_assignment_account(data)
        if account is None:
            logger.warning("Paystack DVA assignment success has no matching account")
            return

        dva = data.get("dedicated_account") or data
        bank = dva.get("bank") or {}
        account_number = dva.get("account_number")
        bank_name = bank.get("name")
        if not isinstance(account_number, str) or not isinstance(bank_name, str):
            raise InvalidWebhookEventError("Malformed Paystack DVA assignment event")

        customer = data.get("customer") or {}
        customer_code = customer.get("customer_code") or data.get("customer_code")
        dva_id = dva.get("id")
        if customer_code:
            account.provider_customer_code = str(customer_code)
        if dva_id is not None:
            account.provider_dva_id = str(dva_id)
        account.bank_account_number = account_number
        account.bank_name = bank_name
        account.dva_status = dva_provisioning_status.assigned
        account.provider_error = None
        account.assigned_at = datetime.now(timezone.utc)
        self.notification_service.create(
            recipient_user_id=account.owner_user_id,
            event_key=f"dva:{account.dva_id}:assigned",
            event_type="dva.ready",
            title="Dedicated account ready",
            body="Your dedicated account is ready. Open CampusPay to view the details.",
            data={"target_path": "/wallet"},
        )

    async def _process_dva_assignment_failure(self, data: dict) -> None:
        account = await self._get_dva_assignment_account(data)
        if account is None:
            logger.warning("Paystack DVA assignment failure has no matching account")
            return
        account.dva_status = dva_provisioning_status.failed
        account.provider_error = "provider_assignment_failed"

    async def _process_wallet_funding(self, event_reference: str, data: dict) -> None:
        customer = data.get("customer") or {}
        customer_code = customer.get("customer_code")
        amount_kobo = data.get("amount")
        if (
            not customer_code
            or type(amount_kobo) is not int
            or amount_kobo <= 0
            or not isinstance(data.get("reference"), str)
            or not data["reference"].strip()
            or data["reference"] != event_reference
        ):
            raise InvalidWebhookEventError("Malformed Paystack charge event")

        if self.transaction_client is None:
            raise InvalidWebhookEventError(
                "Paystack transaction verification is required before wallet credit.",
                status_code=503,
            )

        verified = await self.transaction_client.verify(event_reference)
        verified_customer = verified.get("customer") or {}
        provider_fee_kobo = verified.get("fees")
        verified_amount = verified.get("amount")
        if (
            verified.get("status") != "success"
            or verified.get("reference") != event_reference
            or type(verified_amount) is not int
            or verified_amount != amount_kobo
            or verified.get("currency") != "NGN"
            or verified_customer.get("customer_code") != customer_code
        ):
            raise InvalidWebhookEventError(
                "Paystack transaction verification did not match the webhook.",
                status_code=409,
            )
        if (
            type(provider_fee_kobo) is not int
            or provider_fee_kobo < 0
            or provider_fee_kobo >= amount_kobo
        ):
            raise InvalidWebhookEventError("Malformed Paystack transaction fee")

        dva = await self.repository.get_dva_by_customer_code(customer_code)
        if dva is None:
            logger.warning(
                "Paystack charge has no matching CampusPay DVA customer: %s",
                customer_code,
            )
            return
        wallet = await self.repository.get_wallet_for_update(dva.owner_user_id)
        if wallet is None:
            raise InvalidWebhookEventError(
                "Wallet not provisioned for this DVA", status_code=409
            )
        await self._post_wallet_funding(
            event_reference,
            amount_kobo,
            provider_fee_kobo,
            dva.owner_user_id,
            wallet,
        )

    async def _post_wallet_funding(
        self,
        event_reference: str,
        amount_kobo: int,
        provider_fee_kobo: int,
        user_id: str,
        wallet,
    ) -> None:
        credited_amount_kobo = amount_kobo - provider_fee_kobo
        student_account = await self._get_or_create_ledger_account(
            accounttype.student_wallet, user_id
        )
        provider_account = await self._get_or_create_ledger_account(
            accounttype.external_paystack, None
        )
        journal = Journal(
            reference=f"paystack:charge:{event_reference}",
            reason="student_wallet_funding",
        )
        self.repository.add_journal(journal)
        await self.session.flush()
        self.repository.add_journal_entries(
            [
                JournalEntry(
                    journal_id=journal.journal_id,
                    account_id=provider_account.account_id,
                    entry_type=entrytype.debit,
                    amount_kobo=credited_amount_kobo,
                ),
                JournalEntry(
                    journal_id=journal.journal_id,
                    account_id=student_account.account_id,
                    entry_type=entrytype.credit,
                    amount_kobo=credited_amount_kobo,
                ),
            ]
        )
        wallet.balance_kobo += credited_amount_kobo
        wallet.updated_at = datetime.now(timezone.utc)
        student_account.balance_kobo += credited_amount_kobo
        provider_account.balance_kobo += credited_amount_kobo
        fee_naira = provider_fee_kobo / 100
        self.notification_service.create(
            recipient_user_id=user_id,
            event_key=(
                f"wallet-funding:{hashlib.sha256(event_reference.encode()).hexdigest()}"
            ),
            event_type="wallet.funded",
            title="Wallet funded",
            body=(
                f"Your deposit was received. Paystack's ₦{fee_naira:,.2f} "
                f"transfer fee was deducted, and ₦{credited_amount_kobo / 100:,.2f} "
                "was added to your wallet."
            ),
            data={
                "amount_kobo": credited_amount_kobo,
                "gross_amount_kobo": amount_kobo,
                "provider_fee_kobo": provider_fee_kobo,
                "target_path": "/wallet",
            },
        )

    async def _get_or_create_ledger_account(
        self, account_type: accounttype, user_id: str | None
    ) -> LedgerAccount:
        account = await self.repository.get_ledger_account(
            account_type=account_type,
            user_id=user_id,
            currency="NGN",
            for_update=True,
        )
        if account is not None:
            return account
        account = LedgerAccount(
            account_type=account_type,
            user_id=user_id,
            currency="NGN",
            balance_kobo=0,
        )
        try:
            # The row lock above protects existing balances. A savepoint also
            # makes lazy first-use creation safe when concurrent webhooks race
            # to create the same user or system account under its unique key.
            async with self.session.begin_nested():
                self.repository.add_ledger_account(account)
                await self.session.flush()
        except IntegrityError:
            account = await self.repository.get_ledger_account(
                account_type=account_type,
                user_id=user_id,
                currency="NGN",
                for_update=True,
            )
            if account is None:
                raise
        return account

    async def _process_transfer_result(self, event_type: str, data: dict) -> None:
        payout = await self.repository.get_rep_payout_for_update(data.get("reference"))
        if payout is None:
            # Legacy order-transfer records are retained for historical audit,
            # but no longer drive order payment state in the rebuilt lifecycle.
            return
        if event_type == "transfer.reversed":
            # A reversal may return principal, fees, stamp duty, or some combination.
            # Hold it for reconciliation instead of guessing which rep balance to restore.
            payout.status = payoutstatus.review_required
            payout.failure_reason = "provider_reversal_requires_reconciliation"
            payout.provider_transfer_code = self._provider_transfer_code(data)
            return
        if payout.status in {
            payoutstatus.succeeded,
            payoutstatus.failed,
            payoutstatus.review_required,
            payoutstatus.reversed,
        }:
            return

        if event_type == "transfer.success":
            actual_transfer_fee_kobo = data.get("fee_charged")
            actual_principal_kobo = data.get("amount")
            transfer_code = self._provider_transfer_code(data)
            if (
                not isinstance(actual_principal_kobo, int)
                or isinstance(actual_principal_kobo, bool)
                or actual_principal_kobo != payout.principal_kobo
            ):
                payout.status = payoutstatus.review_required
                payout.failure_reason = "provider_amount_or_transfer_fee_mismatch_or_missing"
                payout.provider_transfer_code = transfer_code
                return

            test_transfer_has_no_fee = (
                data.get("domain") == "test"
                and type(actual_transfer_fee_kobo) is int
                and actual_transfer_fee_kobo == 0
            )
            live_fee_reconciliation_pending = data.get("domain") == "live"
            if not live_fee_reconciliation_pending and (
                type(actual_transfer_fee_kobo) is not int
                or (
                    actual_transfer_fee_kobo != payout.transfer_fee_kobo
                    and not test_transfer_has_no_fee
                )
            ):
                payout.status = payoutstatus.review_required
                payout.provider_transfer_code = transfer_code
                payout.failure_reason = "provider_amount_or_transfer_fee_mismatch_or_missing"
                return

            await self.ledger_service.post(
                JournalDraft(
                    reference=f"payout:{payout.payout_id}:settle",
                    reason="rep_payout_succeeded",
                    lines=(
                        LedgerLineDraft(
                            account_id=payout.in_progress_account_id,
                            entry_type=entrytype.debit,
                            amount_kobo=payout.total_debit_kobo,
                        ),
                        LedgerLineDraft(
                            account_id=(
                                await self._get_or_create_ledger_account(
                                    accounttype.external_paystack, None
                                )
                            ).account_id,
                            entry_type=entrytype.credit,
                            amount_kobo=payout.total_debit_kobo,
                        ),
                    ),
                )
            )
            payout.status = payoutstatus.succeeded
            # transfer.success confirms the recipient was paid. Reconcile the
            # separately posted live fee in the background; never leave the
            # rep's payout in a non-terminal state while waiting for it.
            payout.failure_reason = (
                "provider_fee_pending" if live_fee_reconciliation_pending else None
            )
            payout.provider_transfer_code = self._provider_transfer_code(data)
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
            return

        if event_type == "transfer.failed":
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
            payout.failure_reason = self._safe_transfer_reason(data.get("reason"))
            payout.provider_transfer_code = self._provider_transfer_code(data)
            payout.resolved_at = datetime.now(timezone.utc)
            self.notification_service.create(
                recipient_user_id=payout.rep_id,
                event_key=f"payout:{payout.payout_id}:failed",
                event_type="payout.failed",
                title="Payout failed",
                body="Your payout failed. The reserved amount has been returned to your available proceeds.",
                data={
                    "payout_id": payout.payout_id,
                    "target_path": "/rep/payouts",
                },
            )
            return

    @staticmethod
    def _provider_transfer_code(data: dict) -> str | None:
        code = data.get("transfer_code")
        return str(code)[:255] if code is not None else None

    @staticmethod
    def _safe_transfer_reason(reason: object) -> str:
        if not isinstance(reason, str) or not reason.strip():
            return "provider_transfer_failed"
        return " ".join(reason.split())[:200]
