from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from app.models.notifications import Notification
from app.models.notifications import PushDelivery, PushSubscription
from app.schemas.notifications import PushSubscriptionRequest
from app.services.errors import NotificationNotFoundError
from app.services.notification_service import NotificationService
from app.services.push_delivery_worker import PushDeliveryWorker


def test_subscription_requires_https_and_supported_browser_push_host():
    good = PushSubscriptionRequest.model_validate(
        {
            "endpoint": "https://fcm.googleapis.com/fcm/send/subscription-token",
            "keys": {"p256dh": "p" * 32, "auth": "a" * 16},
        }
    )
    assert good.endpoint.scheme == "https"

    for endpoint in (
        "http://fcm.googleapis.com/fcm/send/token",
        "https://127.0.0.1/internal",
        "https://attacker.example/push",
    ):
        with pytest.raises(ValidationError):
            PushSubscriptionRequest.model_validate(
                {
                    "endpoint": endpoint,
                    "keys": {"p256dh": "p" * 32, "auth": "a" * 16},
                }
            )


@pytest.mark.asyncio
async def test_notification_is_added_to_callers_business_transaction():
    session = MagicMock()
    repository = MagicMock()
    service = NotificationService(session, repository)

    result = service.create(
        recipient_user_id="rep-1",
        event_key="order:order-1:paid:rep",
        event_type="order.paid",
        title="New purchase",
        body="A purchase was made.",
        data={"order_id": "order-1"},
    )

    assert isinstance(result, Notification)
    assert result.recipient_user_id == "rep-1"
    assert result.event_key == "order:order-1:paid:rep"
    repository.add.assert_called_once_with(result)
    session.commit.assert_not_called()


@pytest.mark.asyncio
async def test_user_cannot_mark_another_users_notification_read():
    session = AsyncMock()
    repository = MagicMock()
    repository.get_for_user_for_update = AsyncMock(return_value=None)
    service = NotificationService(session, repository)

    with pytest.raises(NotificationNotFoundError):
        await service.mark_read("student-1", "notification-owned-by-other-user")

    session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_registering_existing_browser_subscription_reassigns_it_safely():
    session = AsyncMock()
    repository = MagicMock()
    subscription = PushSubscription(
        subscription_id="subscription-1",
        user_id="old-user",
        endpoint="https://fcm.googleapis.com/fcm/send/token",
        p256dh_key="old-key",
        auth_key="old-auth",
        active=True,
        associated_at=datetime(2026, 10, 1, tzinfo=timezone.utc),
    )
    repository.get_subscription_by_endpoint = AsyncMock(return_value=subscription)
    repository.cancel_queued_deliveries_for_subscription = AsyncMock()
    service = NotificationService(session, repository)
    request = PushSubscriptionRequest.model_validate(
        {
            "endpoint": "https://fcm.googleapis.com/fcm/send/token",
            "keys": {"p256dh": "p" * 32, "auth": "a" * 16},
        }
    )

    response = await service.register_subscription("new-user", request)

    assert response.subscription_id == "subscription-1"
    assert subscription.user_id == "new-user"
    assert subscription.active is True
    assert subscription.associated_at > datetime(2026, 10, 1, tzinfo=timezone.utc)
    repository.cancel_queued_deliveries_for_subscription.assert_awaited_once_with(
        "subscription-1"
    )
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_fanout_persists_delivery_rows_for_active_user_subscriptions():
    from app.repositories.notifications import NotificationRepository

    now = datetime.now(timezone.utc)
    notification = Notification(
        notification_id="notification-1",
        recipient_user_id="rep-1",
        event_key="order:1:paid:rep",
        event_type="order.paid",
        title="New purchase",
        body="A purchase was made.",
        created_at=now,
    )
    subscription = PushSubscription(
        subscription_id="subscription-1",
        user_id="rep-1",
        endpoint="https://fcm.googleapis.com/fcm/send/token",
        p256dh_key="p" * 32,
        auth_key="a" * 16,
        active=True,
        created_at=now,
        associated_at=now,
    )
    notification_result = MagicMock()
    notification_result.scalars.return_value.all.return_value = [notification]
    subscription_result = MagicMock()
    subscription_result.scalars.return_value.all.return_value = [subscription]
    session = AsyncMock()
    session.execute = AsyncMock(
        side_effect=[notification_result, subscription_result]
    )
    session.add = MagicMock()
    repository = NotificationRepository(session)

    count = await repository.fanout_batch(limit=50, now=now)

    assert count == 1
    assert notification.push_enqueued_at == now
    delivery = session.add.call_args.args[0]
    assert isinstance(delivery, PushDelivery)
    assert delivery.notification_id == "notification-1"
    assert delivery.subscription_id == "subscription-1"
    session.flush.assert_awaited_once()


def test_push_payload_excludes_sensitive_notification_data():
    notification = SimpleNamespace(
        notification_id="notification-1",
        event_type="wallet.funded",
        title="Wallet funded",
        body="A deposit was received.",
        data={"amount_kobo": 2_000_000, "target_path": "/wallet"},
    )
    delivery = SimpleNamespace(delivery_id="delivery-1")
    subscription = SimpleNamespace(
        endpoint="https://fcm.googleapis.com/fcm/send/secret",
        p256dh_key="public-key",
        auth_key="auth-secret",
    )

    snapshot = PushDeliveryWorker._snapshot((delivery, notification, subscription))

    assert snapshot.payload["data"] == {
        "notification_id": "notification-1",
        "target_path": "/wallet",
    }
    assert "amount_kobo" not in str(snapshot.payload)
    assert snapshot.payload["tag"] == "campuspay-notification-1"


def test_push_worker_extracts_provider_status_for_subscription_cleanup():
    error = RuntimeError("expired subscription")
    error.status_code = 410
    assert PushDeliveryWorker._status_code(error) == 410


def test_webpush_sender_uses_encrypted_vapid_delivery(monkeypatch):
    send = MagicMock()
    monkeypatch.setattr("pywebpush.webpush", send)
    subscription = {
        "endpoint": "https://fcm.googleapis.com/fcm/send/token",
        "keys": {"p256dh": "public", "auth": "secret"},
    }
    payload = {"title": "CampusPay", "body": "A new event is ready."}

    PushDeliveryWorker._send_web_push(
        subscription, payload, "private-vapid-key", "mailto:support@campuspay.app"
    )

    kwargs = send.call_args.kwargs
    assert kwargs["subscription_info"] == subscription
    assert kwargs["vapid_private_key"] == "private-vapid-key"
    assert kwargs["vapid_claims"] == {"sub": "mailto:support@campuspay.app"}
    assert kwargs["ttl"] == 86400
    assert kwargs["timeout"] == 10
