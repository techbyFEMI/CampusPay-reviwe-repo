from datetime import datetime, timezone
import asyncio
import bcrypt
import hashlib
import json
import secrets
import base64

import jwt
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.domain.ledger import JournalDraft, LedgerLineDraft
from app.models.enums import accounttype, approles, deliverystat, entrytype, paymentstat
from app.models.idempotency import IdempotencyKey
from app.models.ledger import LedgerAccount
from app.models.orders import orders
from app.models.wallet import wallets
from app.repositories.ledger import LedgerRepository
from app.repositories.feature_flags import FeatureFlagRepository
from app.repositories.orders import OrderRepository
from app.repositories.user import UserRepository
from app.repositories.wallet import WalletRepository
from app.services.ledger_service import InsufficientLedgerBalanceError, LedgerService
from app.services.feature_flag_service import FeatureFlagService
from app.services.notification_service import NotificationService
from app.schemas.orders import (
    PendingTransactionItem,
    PlaceOrderResponse,
    RepOrderItem,
)
from app.services.errors import (
    AccessDeniedError,
    IdempotencyConflictError,
    InvalidDeliveryCodeError,
    InvalidOrderStateError,
    InvalidQRTokenError,
    InvalidTransactionPinError,
    InsufficientWalletBalanceError,
    LedgerBalanceMismatchError,
    OrderNotFoundError,
    ProductNotFoundError,
    UserNotFoundError,
)


ORDER_SERVICE_CHARGE_KOBO = 2_000
ORDER_CASHBACK_KOBO = 500
ORDER_CASHBACK_POLICY_NAME = "cashback-v"


class OrderService:
    def __init__(
        self,
        session: AsyncSession,
        order_repository: OrderRepository,
        user_repository: UserRepository,
        wallet_repository: WalletRepository,
        ledger_repository: LedgerRepository,
        feature_flag_service: FeatureFlagService | None = None,
    ):
        self.session = session
        self.notification_service = NotificationService(session)
        self.order_repository = order_repository
        self.user_repository = user_repository
        self.wallet_repository = wallet_repository
        self.ledger_service = LedgerService(ledger_repository)
        self.feature_flag_service = feature_flag_service or FeatureFlagService(
            session,
            FeatureFlagRepository(session),
            user_repository,
        )

    async def place_order(
        self,
        *,
        student_id: str,
        rep_id: str,
        product_id: str,
        pin: str,
        idempotency_key: str | None,
    ) -> PlaceOrderResponse:
        student = await self.user_repository.get_user_by_id(
            student_id, for_update=True
        )
        self._validate_student_for_order(student)
        await self._verify_transaction_pin(pin, student.transaction_pin_hash)
        return await self._place_order_after_pin(
            student_id=student_id,
            rep_id=rep_id,
            product_id=product_id,
            idempotency_key=idempotency_key,
        )

    async def _place_order_after_pin(
        self,
        *,
        student_id: str,
        rep_id: str,
        product_id: str,
        idempotency_key: str | None,
    ) -> PlaceOrderResponse:
        product = await self.order_repository.get_available_product(product_id, rep_id)
        if product is None:
            raise ProductNotFoundError("Available product not found")
        rep = await self.user_repository.get_user_by_id(rep_id, for_update=True)
        self._validate_order_rep(rep, student_id)

        payload_hash = self._order_payload_hash(rep_id, product_id)
        cached = await self._find_cached_response(student_id, idempotency_key)
        if cached is not None:
            return self._validate_idempotency_replay(cached, payload_hash)

        wallet, student_account, rep_account = await self._get_checkout_accounts(
            student_id, rep_id
        )

        cashback_enabled, cashback_policy_version = (
            await self.feature_flag_service.is_cashback_enabled()
        )
        fee_kobo = ORDER_SERVICE_CHARGE_KOBO  # ₦20, independent of cashback state.
        cashback_kobo = ORDER_CASHBACK_KOBO if cashback_enabled else 0
        campuspay_share_kobo = fee_kobo - cashback_kobo
        total_charge_kobo = product.price_kobo + fee_kobo
        if student_account.balance_kobo < total_charge_kobo:
            raise InsufficientWalletBalanceError(
                "Your wallet does not have enough funds for this purchase."
            )
        order = self._new_order(
            student_id,
            rep_id,
            product,
            fee_kobo,
            cashback_kobo=cashback_kobo,
            cashback_enabled=cashback_enabled,
            cashback_policy_version=(
                f"{ORDER_CASHBACK_POLICY_NAME}{cashback_policy_version}"
            ),
            campuspay_share_kobo=campuspay_share_kobo,
        )
        self.order_repository.add_order(order)
        await self.session.flush()
        order.qr_token = self._make_qr_token(order.order_id, rep_id, student_id)
        order.delivery_code_ciphertext = self._encrypt_delivery_code(
            self._make_delivery_code()
        )

        platform_account = await self._get_or_create_system_ledger_account(
            accounttype.platform_revenue
        )
        cashback_account = None
        if cashback_enabled:
            cashback_account = await self._get_or_create_user_ledger_account(
                accounttype.cashback_obligation, student_id
            )
        await self._post_order_payment(
            order,
            student_account,
            rep_account,
            platform_account,
            cashback_account,
            total_charge_kobo,
        )
        order.payment_status = paymentstat.approved
        wallet.balance_kobo = student_account.balance_kobo
        wallet.updated_at = datetime.now(timezone.utc)
        await self._enqueue_order_notifications(order)
        response = self._order_response(order)
        return await self._commit_order(
            student_id, idempotency_key, payload_hash, response
        )

    async def _get_checkout_accounts(
        self, student_id: str, rep_id: str
    ) -> tuple[wallets, LedgerAccount, LedgerAccount]:
        wallet = await self.wallet_repository.get_wallet_for_update(student_id)
        if wallet is None:
            raise UserNotFoundError("Student wallet not found")

        student_account = await self._get_or_create_student_ledger_account(
            student_id, wallet.balance_kobo
        )
        rep_account = await self._get_or_create_user_ledger_account(
            accounttype.rep_clearing, rep_id
        )
        if student_account.balance_kobo != wallet.balance_kobo:
            raise LedgerBalanceMismatchError(
                "Wallet balance needs reconciliation before this order can be placed."
            )
        return wallet, student_account, rep_account

    async def _post_order_payment(
        self,
        order: orders,
        student_account: LedgerAccount,
        rep_account: LedgerAccount,
        platform_account: LedgerAccount,
        cashback_account: LedgerAccount | None,
        total_charge_kobo: int,
    ) -> None:
        lines = [
            LedgerLineDraft(
                account_id=student_account.account_id,
                entry_type=entrytype.debit,
                amount_kobo=total_charge_kobo,
            ),
            LedgerLineDraft(
                account_id=rep_account.account_id,
                entry_type=entrytype.credit,
                amount_kobo=order.item_price_kobo,
            ),
            LedgerLineDraft(
                account_id=platform_account.account_id,
                entry_type=entrytype.credit,
                amount_kobo=order.campuspay_share_kobo,
            ),
        ]
        if cashback_account is not None:
            lines.append(
                LedgerLineDraft(
                    account_id=cashback_account.account_id,
                    entry_type=entrytype.credit,
                    amount_kobo=order.cashback_kobo,
                )
            )
        draft = JournalDraft(
            reference=f"order:{order.order_id}:payment",
            reason="student_order_payment",
            lines=tuple(lines),
        )
        try:
            await self.ledger_service.post(draft)
        except InsufficientLedgerBalanceError as exc:
            raise InsufficientWalletBalanceError(
                "Your wallet does not have enough funds for this purchase."
            ) from exc

        if cashback_account is not None:
            # Both postings share this request's database transaction. The first
            # posting already locks these accounts; reacquiring the overlapping
            # row locks here is safe within the same transaction, and committing
            # only after both postings prevents a stranded cashback obligation.
            award = JournalDraft(
                reference=f"order:{order.order_id}:cashback",
                reason="order_cashback_award",
                lines=(
                    LedgerLineDraft(
                        account_id=cashback_account.account_id,
                        entry_type=entrytype.debit,
                        amount_kobo=order.cashback_kobo,
                    ),
                    LedgerLineDraft(
                        account_id=student_account.account_id,
                        entry_type=entrytype.credit,
                        amount_kobo=order.cashback_kobo,
                    ),
                ),
            )
            await self.ledger_service.post(award)

    async def _commit_order(
        self,
        student_id: str,
        idempotency_key: str | None,
        payload_hash: str,
        response: PlaceOrderResponse,
    ) -> PlaceOrderResponse:
        if idempotency_key:
            self.order_repository.add_idempotency_key(
                IdempotencyKey(
                    caller_user_id=student_id,
                    idempotency_key=idempotency_key,
                    payload_hash=payload_hash,
                    response_body=response.model_dump(),
                    response_status=201,
                )
            )
        try:
            await self.session.commit()
        except IntegrityError:
            await self.session.rollback()
            replay = await self._find_cached_response(student_id, idempotency_key)
            if replay is None:
                raise
            return self._validate_idempotency_replay(replay, payload_hash)
        return response

    async def _enqueue_order_notifications(self, order: orders) -> None:
        common_data = {
            "order_id": order.order_id,
            "product_id": order.product_id,
            "amount_kobo": order.item_price_kobo,
        }
        self.notification_service.create(
            recipient_user_id=order.student_id,
            event_key=f"order:{order.order_id}:paid:student",
            event_type="order.paid",
            title="Purchase successful",
            body=f"Payment for {order.item_description[:180]} was confirmed.",
            data={**common_data, "target_path": "/notifications"},
        )
        self.notification_service.create(
            recipient_user_id=order.rep_id,
            event_key=f"order:{order.order_id}:paid:rep",
            event_type="order.paid",
            title="New purchase",
            body=f"{order.item_description[:180]} was purchased. Proceeds are available.",
            data={**common_data, "target_path": "/rep/orders"},
        )
        if order.cashback_kobo > 0:
            self.notification_service.create(
                recipient_user_id=order.student_id,
                event_key=f"order:{order.order_id}:cashback",
                event_type="cashback.credited",
                title="Cashback added",
                body="Cashback from your purchase has been added to your wallet.",
                data={
                    "order_id": order.order_id,
                    "amount_kobo": order.cashback_kobo,
                    "target_path": "/wallet",
                },
            )

    async def _get_or_create_student_ledger_account(
        self, user_id: str, wallet_balance_kobo: int
    ) -> LedgerAccount:
        account = await self.ledger_service.repository.get_user_account(
            accounttype.student_wallet, user_id
        )
        if account is not None:
            return account
        if wallet_balance_kobo:
            raise LedgerBalanceMismatchError(
                "Wallet balance needs reconciliation before this order can be placed."
            )
        return await self._create_user_ledger_account(
            accounttype.student_wallet, user_id
        )

    async def _get_or_create_user_ledger_account(
        self, account_type: accounttype, user_id: str
    ) -> LedgerAccount:
        account = await self.ledger_service.repository.get_user_account(
            account_type, user_id
        )
        if account is not None:
            return account
        return await self._create_user_ledger_account(account_type, user_id)

    async def _get_or_create_system_ledger_account(
        self, account_type: accounttype
    ) -> LedgerAccount:
        account = await self.ledger_service.repository.get_system_account(account_type)
        if account is not None:
            return account
        account = LedgerAccount(
            account_type=account_type,
            user_id=None,
            balance_kobo=0,
            currency="NGN",
        )
        self.ledger_service.repository.add_account(account)
        await self.session.flush()
        return account

    async def _create_user_ledger_account(
        self, account_type: accounttype, user_id: str
    ) -> LedgerAccount:
        account = LedgerAccount(
            account_type=account_type,
            user_id=user_id,
            balance_kobo=0,
            currency="NGN",
        )
        self.ledger_service.repository.add_account(account)
        await self.session.flush()
        return account

    @staticmethod
    def _validate_student_for_order(student) -> None:
        if student is None:
            raise UserNotFoundError("Student profile not found")
        if student.role != approles.Student:
            raise AccessDeniedError("Only students can place orders")
        if not student.transaction_pin_hash:
            raise InvalidTransactionPinError("Set a transaction PIN before placing orders")

    @staticmethod
    async def _verify_transaction_pin(pin: str, pin_hash: str) -> None:
        valid = await asyncio.to_thread(
            bcrypt.checkpw, pin.encode(), pin_hash.encode()
        )
        if not valid:
            raise InvalidTransactionPinError("Incorrect transaction PIN")

    @staticmethod
    def _validate_order_rep(rep, student_id: str) -> None:
        if rep is None or rep.role not in (approles.Rep, approles.Admin):
            raise UserNotFoundError("Department representative not found")
        if rep.user_id == student_id:
            raise InvalidOrderStateError("Cannot order from your own account")

    @staticmethod
    def _order_payload_hash(rep_id: str, product_id: str) -> str:
        payload = json.dumps(
            {"rep_id": rep_id, "product_id": product_id}, sort_keys=True
        )
        return hashlib.sha256(payload.encode()).hexdigest()

    async def _find_cached_response(self, student_id: str, key: str | None):
        if not key:
            return None
        return await self.order_repository.get_idempotency_key(student_id, key)

    @staticmethod
    def _validate_idempotency_replay(cached, payload_hash: str):
        if cached.payload_hash != payload_hash:
            raise IdempotencyConflictError(
                "Idempotency key was used for another request"
            )
        return PlaceOrderResponse.model_validate(cached.response_body)

    @staticmethod
    def _new_order(
        student_id: str,
        rep_id: str,
        product,
        fee_kobo: int,
        *,
        cashback_kobo: int = 0,
        cashback_enabled: bool = False,
        cashback_policy_version: str | None = None,
        campuspay_share_kobo: int | None = None,
    ) -> orders:
        return orders(
            student_id=student_id,
            rep_id=rep_id,
            product_id=product.product_id,
            item_description=product.name,
            item_price_kobo=product.price_kobo,
            fee_kobo=fee_kobo,
            rep_share_kobo=0,
            campuspay_share_kobo=(
                fee_kobo if campuspay_share_kobo is None else campuspay_share_kobo
            ),
            cashback_kobo=cashback_kobo,
            cashback_enabled=cashback_enabled,
            cashback_policy_version=cashback_policy_version,
            provider_cost_kobo=0,
            payment_status=paymentstat.pending,
            delivery_status=deliverystat.awaiting_delivery,
            qr_token="pending",
        )

    @staticmethod
    def _make_qr_token(order_id: str, rep_id: str, student_id: str) -> str:
        return jwt.encode(
            {"order_id": order_id, "rep_id": rep_id, "student_id": student_id},
            settings.QR_SECRET_KEY,
            algorithm="HS256",
        )

    @staticmethod
    def _make_delivery_code() -> str:
        """Generate a random 6-digit numeric delivery code."""
        return f"{secrets.randbelow(1_000_000):06d}"

    @staticmethod
    def _delivery_code_cipher() -> Fernet:
        """Derive a purpose-specific encryption key from the stable QR secret."""
        key = base64.urlsafe_b64encode(
            hashlib.sha256(
                b"campuspay:delivery-code:v1:" + settings.QR_SECRET_KEY.encode()
            ).digest()
        )
        return Fernet(key)

    @classmethod
    def _encrypt_delivery_code(cls, delivery_code: str) -> str:
        return cls._delivery_code_cipher().encrypt(delivery_code.encode()).decode()

    @classmethod
    def _decrypt_delivery_code(cls, ciphertext: str | None) -> str | None:
        if not ciphertext:
            return None
        try:
            return cls._delivery_code_cipher().decrypt(ciphertext.encode()).decode()
        except (InvalidToken, UnicodeDecodeError) as exc:
            raise InvalidDeliveryCodeError(
                "Delivery code is unavailable; contact support"
            ) from exc

    @staticmethod
    def _order_response(order: orders) -> PlaceOrderResponse:
        return PlaceOrderResponse(
            order_id=order.order_id,
            qr_token=order.qr_token,
            delivery_code=OrderService._decrypt_delivery_code(
                order.delivery_code_ciphertext
            ),
            item_price_kobo=order.item_price_kobo,
            fee_kobo=order.fee_kobo,
            cashback_kobo=order.cashback_kobo,
            cashback_awarded=order.cashback_kobo > 0,
            total_charge_kobo=order.item_price_kobo + order.fee_kobo,
            payment_status=order.payment_status.value,
        )

    async def list_pending_delivery(
        self,
        student_id: str,
        offset: int = 0,
        limit: int = 10,
    ) -> list[PendingTransactionItem]:
        student = await self.user_repository.get_user_by_id(student_id)
        if student is None:
            raise UserNotFoundError(f"User with ID {student_id} not found.")

        rows = await self.order_repository.list_pending_delivery(
            student_id=student_id,
            offset=offset,
            limit=limit,
        )
        return [
            PendingTransactionItem(
                order_id=order.order_id,
                name=order.item_description,
                item_price_kobo=order.item_price_kobo,
                fee_kobo=order.fee_kobo,
                qr_token=order.qr_token,
                delivery_code=self._decrypt_delivery_code(
                    order.delivery_code_ciphertext
                ),
                payment_status=order.payment_status.value,
                delivery_status=order.delivery_status.value,
                rep_id=order.rep_id,
                rep_name=rep_name,
                created_at=order.created_at.isoformat(),
            )
            for order, rep_name in rows
        ]

    async def list_rep_orders(
        self,
        rep_id: str,
        offset: int = 0,
        limit: int = 10,
    ) -> list[RepOrderItem]:
        rep = await self.user_repository.get_user_by_id(rep_id)
        if rep is None:
            raise UserNotFoundError(f"User with ID {rep_id} not found.")
        if rep.role not in (approles.Rep, approles.Admin):
            raise AccessDeniedError("Representative access required")

        rows = await self.order_repository.list_rep_orders(
            rep_id=rep_id,
            offset=offset,
            limit=limit,
        )
        return [
            RepOrderItem(
                order_id=order.order_id,
                item_description=order.item_description,
                item_price_kobo=order.item_price_kobo,
                student_name=student_name,
                student_matric=student_matric,
                created_at=order.created_at.isoformat(),
                payment_status=order.payment_status.value,
                delivery_status=order.delivery_status.value,
                delivered_at=(
                    order.delivered_at.isoformat() if order.delivered_at else None
                ),
            )
            for order, student_name, student_matric in rows
        ]

    async def confirm_delivery(
        self, order_id: str, qr_token: str, rep_id: str
    ) -> dict:
        """Confirm delivery via QR when the rep knows the order_id up front."""
        token_data = self._decode_qr_token(qr_token)
        if token_data.get("order_id") != order_id:
            raise InvalidQRTokenError("QR token does not match this order")
        order = await self.order_repository.get_order_for_update(order_id)
        if order is None:
            raise OrderNotFoundError(f"Order {order_id} not found.")
        self._validate_qr_token(order, token_data, rep_id)
        return await self._finalize_delivery(order)

    async def scan_and_confirm_delivery(self, qr_token: str, rep_id: str) -> dict:
        """Confirm delivery from a raw QR scan with no prior order lookup.

        The rep scans any token from any student in their queue; the order_id
        is read from inside the JWT so no path parameter is needed.
        """
        token_data = self._decode_qr_token(qr_token)
        order_id = token_data.get("order_id")
        if not order_id:
            raise InvalidQRTokenError("QR token is missing order reference")
        order = await self.order_repository.get_order_for_update(order_id)
        if order is None:
            raise OrderNotFoundError(f"Order {order_id} not found.")
        self._validate_qr_token(order, token_data, rep_id)
        return await self._finalize_delivery(order)

    async def confirm_delivery_by_code(
        self, order_id: str, delivery_code: str, rep_id: str
    ) -> dict:
        """Confirm delivery using the student's 6-digit fallback code.

        Use when QR is unavailable: the rep finds the student's name in their
        pending-order list, selects the order, and types the code the student
        reads from their app.
        """
        order = await self.order_repository.get_order_for_update(order_id)
        if order is None:
            raise OrderNotFoundError(f"Order {order_id} not found.")
        failed_attempts_before = order.delivery_code_failed_attempts
        try:
            self._validate_delivery_code(order, delivery_code, rep_id)
        except InvalidDeliveryCodeError:
            # The order row is locked, so the failed-attempt counter is safe
            # across workers. Persist failed guesses before returning the error.
            if order.delivery_code_failed_attempts != failed_attempts_before:
                await self.session.commit()
            raise
        return await self._finalize_delivery(order)

    async def _finalize_delivery(self, order: orders) -> dict:
        """Apply the delivery state change and notification for any confirmed path."""
        order.delivery_status = deliverystat.delivered
        order.delivered_at = datetime.now(timezone.utc)
        self.notification_service.create(
            recipient_user_id=order.student_id,
            event_key=f"order:{order.order_id}:delivered:student",
            event_type="order.delivered",
            title="Delivery confirmed",
            body=f"Delivery of {order.item_description[:180]} was confirmed.",
            data={
                "order_id": order.order_id,
                "product_id": order.product_id,
                "target_path": "/orders",
            },
        )
        await self.session.commit()
        student = await self.user_repository.get_user_by_id(order.student_id)
        return self._delivery_response(order, student)

    @staticmethod
    def _decode_qr_token(qr_token: str) -> dict:
        try:
            return jwt.decode(
                qr_token, settings.QR_SECRET_KEY, algorithms=["HS256"]
            )
        except jwt.InvalidTokenError as exc:
            raise InvalidQRTokenError("Invalid QR token") from exc

    @staticmethod
    def _validate_qr_token(order, token_data: dict, rep_id: str) -> None:
        """Validate a decoded QR token against the fetched order and rep identity."""
        if token_data.get("rep_id") != rep_id:
            raise AccessDeniedError("This QR code is only valid for its representative")
        if order.rep_id != rep_id:
            raise AccessDeniedError("This order belongs to another representative")
        if token_data.get("student_id") != order.student_id:
            raise InvalidQRTokenError("QR token does not match this order")
        if order.payment_status != paymentstat.approved:
            raise InvalidOrderStateError("Payment has not been approved")
        if order.delivery_status == deliverystat.delivered:
            raise InvalidOrderStateError("This order has already been delivered")

    @staticmethod
    def _validate_delivery_code(order, delivery_code: str, rep_id: str) -> None:
        """Validate a 6-digit fallback code against the order and rep identity."""
        if order.rep_id != rep_id:
            raise AccessDeniedError("This order belongs to another representative")
        if order.payment_status != paymentstat.approved:
            raise InvalidOrderStateError("Payment has not been approved")
        if order.delivery_status == deliverystat.delivered:
            raise InvalidOrderStateError("This order has already been delivered")
        stored = OrderService._decrypt_delivery_code(
            order.delivery_code_ciphertext
        )
        if not stored:
            raise InvalidDeliveryCodeError(
                "This order does not have a delivery code"
            )
        if order.delivery_code_failed_attempts >= 5:
            raise InvalidDeliveryCodeError(
                "Delivery code is locked; contact support"
            )
        if not secrets.compare_digest(delivery_code, stored):
            order.delivery_code_failed_attempts += 1
            raise InvalidDeliveryCodeError(
                "Incorrect delivery code; contact support after five failed attempts"
            )

    @staticmethod
    def _delivery_response(order, student) -> dict:
        return {
            "message": "Delivery confirmed",
            "order_id": order.order_id,
            "student_name": student.full_name if student else "Student",
            "student_matric": student.matric_number if student else None,
            "item_description": order.item_description,
            "delivery_status": order.delivery_status.value,
            "delivered_at": order.delivered_at.isoformat(),
        }
