"""Tests for the general-scan and 6-digit fallback delivery confirmation paths."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import jwt
import pytest

from app.models.enums import deliverystat, paymentstat
from app.services.errors import (
    AccessDeniedError,
    InvalidDeliveryCodeError,
    InvalidOrderStateError,
    InvalidQRTokenError,
    OrderNotFoundError,
)
from app.services.order_service import OrderService

QR_SECRET = "test-secret-key-at-least-32-bytes-long"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_token(order_id: str, rep_id: str, student_id: str, secret: str = QR_SECRET) -> str:
    return jwt.encode(
        {"order_id": order_id, "rep_id": rep_id, "student_id": student_id},
        secret,
        algorithm="HS256",
    )


def _make_order(
    *,
    order_id: str = "order-1",
    rep_id: str = "rep-1",
    student_id: str = "student-1",
    payment_status=paymentstat.approved,
    delivery_status=deliverystat.awaiting_delivery,
    delivery_code: str | None = "123456",
    delivery_code_failed_attempts: int = 0,
) -> SimpleNamespace:
    """Return a plain namespace that quacks like an orders ORM row."""
    return SimpleNamespace(
        order_id=order_id,
        rep_id=rep_id,
        student_id=student_id,
        product_id="product-1",
        item_description="CSC manual",
        item_price_kobo=500_000,
        fee_kobo=2_000,
        payment_status=payment_status,
        delivery_status=delivery_status,
        delivery_code=delivery_code,
        delivery_code_failed_attempts=delivery_code_failed_attempts,
        cashback_kobo=0,
        delivered_at=None,
    )


def _make_service(order: SimpleNamespace | None, monkeypatch) -> OrderService:
    """Build a minimal OrderService with mock collaborators and patched QR secret."""
    monkeypatch.setattr("app.core.config.settings.QR_SECRET_KEY", QR_SECRET)

    session = AsyncMock()
    service = OrderService.__new__(OrderService)
    service.session = session

    order_repo = MagicMock()
    order_repo.get_order_for_update = AsyncMock(return_value=order)
    service.order_repository = order_repo

    user_repo = MagicMock()
    user_repo.get_user_by_id = AsyncMock(
        return_value=SimpleNamespace(full_name="Ada Okafor", matric_number="CSC/25/001")
    )
    service.user_repository = user_repo

    notif = MagicMock()
    notif.create = MagicMock()
    service.notification_service = notif

    if order is not None:
        plaintext_code = getattr(order, "delivery_code", None)
        order.delivery_code_ciphertext = (
            OrderService._encrypt_delivery_code(plaintext_code)
            if plaintext_code is not None
            else None
        )
        if hasattr(order, "delivery_code"):
            del order.delivery_code

    return service


# ---------------------------------------------------------------------------
# Feature 1 — General QR scan (no order_id path param)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_general_scan_confirms_delivery_without_order_id_path_param(monkeypatch):
    """The rep scans any QR; the order_id is resolved from the JWT payload."""
    order = _make_order()
    service = _make_service(order, monkeypatch)

    token = _make_token("order-1", "rep-1", "student-1")
    result = await service.scan_and_confirm_delivery(qr_token=token, rep_id="rep-1")

    assert result["order_id"] == "order-1"
    assert result["delivery_status"] == "delivered"
    assert order.delivery_status == deliverystat.delivered
    service.order_repository.get_order_for_update.assert_awaited_once_with("order-1")
    service.session.commit.assert_awaited_once()
    service.notification_service.create.assert_called_once()


@pytest.mark.asyncio
async def test_general_scan_rejects_token_signed_with_wrong_secret(monkeypatch):
    """A tampered or cross-environment token must be rejected before any DB access."""
    order = _make_order()
    service = _make_service(order, monkeypatch)

    bad_token = _make_token("order-1", "rep-1", "student-1", secret="wrong-secret-that-is-also-long-enough")
    with pytest.raises(InvalidQRTokenError):
        await service.scan_and_confirm_delivery(qr_token=bad_token, rep_id="rep-1")

    service.session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_general_scan_rejects_qr_belonging_to_another_rep(monkeypatch):
    """A rep cannot confirm delivery of another rep's order."""
    order = _make_order(rep_id="rep-1")
    service = _make_service(order, monkeypatch)

    # Token says rep-2 owns this order but the DB record has rep-1
    token = _make_token("order-1", "rep-2", "student-1")
    with pytest.raises(AccessDeniedError):
        await service.scan_and_confirm_delivery(qr_token=token, rep_id="rep-2")

    service.session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_general_scan_is_idempotent_on_already_delivered_order(monkeypatch):
    """Scanning a QR for an already-delivered order must raise, not double-confirm."""
    order = _make_order(delivery_status=deliverystat.delivered)
    service = _make_service(order, monkeypatch)

    token = _make_token("order-1", "rep-1", "student-1")
    with pytest.raises(InvalidOrderStateError):
        await service.scan_and_confirm_delivery(qr_token=token, rep_id="rep-1")

    service.session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_general_scan_rejects_order_not_found(monkeypatch):
    service = _make_service(None, monkeypatch)

    token = _make_token("order-ghost", "rep-1", "student-1")
    with pytest.raises(OrderNotFoundError):
        await service.scan_and_confirm_delivery(qr_token=token, rep_id="rep-1")


# ---------------------------------------------------------------------------
# Feature 2 — 6-digit delivery code fallback
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_delivery_code_confirms_when_correct(monkeypatch):
    """The correct 6-digit code confirms delivery and posts the notification."""
    order = _make_order(delivery_code="482901")
    service = _make_service(order, monkeypatch)

    result = await service.confirm_delivery_by_code(
        order_id="order-1", delivery_code="482901", rep_id="rep-1"
    )

    assert result["delivery_status"] == "delivered"
    assert order.delivery_status == deliverystat.delivered
    service.session.commit.assert_awaited_once()
    service.notification_service.create.assert_called_once()


@pytest.mark.asyncio
async def test_delivery_code_rejects_wrong_code(monkeypatch):
    """An incorrect code increments and persists its per-order attempt count."""
    order = _make_order(delivery_code="482901")
    service = _make_service(order, monkeypatch)

    with pytest.raises(InvalidDeliveryCodeError):
        await service.confirm_delivery_by_code(
            order_id="order-1", delivery_code="000000", rep_id="rep-1"
        )

    assert order.delivery_status == deliverystat.awaiting_delivery
    assert order.delivery_code_failed_attempts == 1
    service.session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_delivery_code_rejects_order_belonging_to_another_rep(monkeypatch):
    """The rep_id on the order is the gating identity check, not a path param."""
    order = _make_order(rep_id="rep-99", delivery_code="123456")
    service = _make_service(order, monkeypatch)

    with pytest.raises(AccessDeniedError):
        await service.confirm_delivery_by_code(
            order_id="order-1", delivery_code="123456", rep_id="rep-1"
        )

    service.session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_delivery_code_locks_after_five_wrong_attempts(monkeypatch):
    order = _make_order(delivery_code="482901", delivery_code_failed_attempts=4)
    service = _make_service(order, monkeypatch)

    with pytest.raises(InvalidDeliveryCodeError, match="five failed attempts"):
        await service.confirm_delivery_by_code(
            order_id="order-1", delivery_code="000000", rep_id="rep-1"
        )

    assert order.delivery_code_failed_attempts == 5
    service.session.commit.assert_awaited_once()
    order.delivery_code_failed_attempts = 5
    service.session.commit.reset_mock()
    with pytest.raises(InvalidDeliveryCodeError, match="locked"):
        await service.confirm_delivery_by_code(
            order_id="order-1", delivery_code="482901", rep_id="rep-1"
        )
    service.session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_delivery_code_rejects_already_delivered_order(monkeypatch):
    order = _make_order(delivery_status=deliverystat.delivered, delivery_code="123456")
    service = _make_service(order, monkeypatch)

    with pytest.raises(InvalidOrderStateError):
        await service.confirm_delivery_by_code(
            order_id="order-1", delivery_code="123456", rep_id="rep-1"
        )

    service.session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_delivery_code_rejects_order_without_code(monkeypatch):
    """Orders created before the feature was deployed have no code column value."""
    order = _make_order(delivery_code=None)
    service = _make_service(order, monkeypatch)

    with pytest.raises(InvalidDeliveryCodeError):
        await service.confirm_delivery_by_code(
            order_id="order-1", delivery_code="123456", rep_id="rep-1"
        )

    service.session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_delivery_code_rejects_unapproved_payment(monkeypatch):
    order = _make_order(payment_status=paymentstat.pending, delivery_code="123456")
    service = _make_service(order, monkeypatch)

    with pytest.raises(InvalidOrderStateError):
        await service.confirm_delivery_by_code(
            order_id="order-1", delivery_code="123456", rep_id="rep-1"
        )

    service.session.commit.assert_not_awaited()


# ---------------------------------------------------------------------------
# Unit test — code generation
# ---------------------------------------------------------------------------


def test_delivery_code_is_always_six_numeric_digits():
    for _ in range(200):
        code = OrderService._make_delivery_code()
        assert len(code) == 6, f"Expected length 6, got {len(code)}"
        assert code.isdigit(), f"Expected digits only, got {code!r}"
        assert 0 <= int(code) <= 999_999


def test_delivery_code_is_encrypted_at_rest_and_round_trips(monkeypatch):
    monkeypatch.setattr("app.core.config.settings.QR_SECRET_KEY", QR_SECRET)
    code = "004281"
    encrypted = OrderService._encrypt_delivery_code(code)

    assert encrypted != code
    assert len(encrypted) <= 128
    assert OrderService._decrypt_delivery_code(encrypted) == code
    assert OrderService._decrypt_delivery_code(None) is None
