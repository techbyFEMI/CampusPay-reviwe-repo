"""Durable, retryable delivery of persisted notifications to browser push services."""

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import settings
from app.models.notifications import Notification, PushDelivery, PushSubscription
from app.repositories.notifications import NotificationRepository


logger = logging.getLogger(__name__)
_MAX_ATTEMPTS = 8
_BATCH_SIZE = 50
_LEASE = timedelta(seconds=90)


class PushDeliveryWorker:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        sender=None,
        private_key: str | None = None,
        subject: str | None = None,
    ):
        self.session_factory = session_factory
        self.sender = sender or self._send_web_push
        self.private_key = private_key or settings.WEB_PUSH_VAPID_PRIVATE_KEY
        self.subject = subject or settings.WEB_PUSH_VAPID_SUBJECT

    async def run_forever(self) -> None:
        while True:
            try:
                processed = await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("push_delivery_worker_iteration_failed")
                processed = False
            await asyncio.sleep(0.25 if processed else 4)

    async def run_once(self) -> bool:
        now = datetime.now(timezone.utc)
        async with self.session_factory() as session:
            repository = NotificationRepository(session)
            await self._close_exhausted_leases(session, now)
            fanned_out = await repository.fanout_batch(limit=_BATCH_SIZE, now=now)
            claimed = await repository.claim_delivery_batch(
                limit=_BATCH_SIZE,
                now=now,
                lease_until=now + _LEASE,
            )
            deliveries = [self._snapshot(row) for row in claimed]
            await session.commit()

        for delivery in deliveries:
            try:
                await asyncio.to_thread(
                    self.sender,
                    delivery.subscription,
                    delivery.payload,
                    self.private_key,
                    self.subject,
                )
            except Exception as exc:
                status_code = self._status_code(exc)
                await self._record_failure(delivery, status_code)
            else:
                await self._record_success(delivery.delivery_id)
        return bool(fanned_out or deliveries)

    async def _record_success(self, delivery_id: str) -> None:
        async with self.session_factory() as session:
            delivery = await session.get(PushDelivery, delivery_id)
            if delivery is None or delivery.status != "sending":
                return
            delivery.status = "sent"
            delivery.sent_at = datetime.now(timezone.utc)
            delivery.lease_until = None
            delivery.last_error = None
            await session.commit()

    async def _record_failure(self, snapshot, status_code: int | None) -> None:
        now = datetime.now(timezone.utc)
        async with self.session_factory() as session:
            delivery = await session.get(PushDelivery, snapshot.delivery_id)
            if delivery is None or delivery.status != "sending":
                return
            if status_code in {404, 410}:
                subscription = await session.get(PushSubscription, delivery.subscription_id)
                if subscription is not None:
                    subscription.active = False
                delivery.status = "expired"
                delivery.last_error = f"provider_{status_code}"
            elif delivery.attempts >= _MAX_ATTEMPTS:
                delivery.status = "dead"
                delivery.last_error = (
                    f"provider_{status_code}" if status_code else "delivery_error"
                )
            else:
                delay_seconds = min(15 * (2 ** max(delivery.attempts - 1, 0)), 3600)
                delivery.status = "pending"
                delivery.next_attempt_at = now + timedelta(seconds=delay_seconds)
                delivery.last_error = (
                    f"provider_{status_code}" if status_code else "delivery_error"
                )
            delivery.lease_until = None
            await session.commit()

    async def _close_exhausted_leases(self, session, now: datetime) -> None:
        await session.execute(
            update(PushDelivery)
            .where(
                PushDelivery.status == "sending",
                PushDelivery.attempts >= _MAX_ATTEMPTS,
                PushDelivery.lease_until < now,
            )
            .values(status="dead", last_error="delivery_lease_expired", lease_until=None)
        )

    @staticmethod
    def _snapshot(row):
        delivery, notification, subscription = row
        payload = {
            "notification_id": notification.notification_id,
            "event_type": notification.event_type,
            "title": notification.title,
            "body": notification.body,
            "tag": f"campuspay-{notification.notification_id}",
            # Push previews intentionally omit amounts and account details.
            # The authenticated inbox is the source for full notification data.
            "data": {
                "notification_id": notification.notification_id,
                "target_path": (notification.data or {}).get(
                    "target_path", "/notifications"
                ),
            },
        }
        return _DeliverySnapshot(
            delivery_id=delivery.delivery_id,
            payload=payload,
            subscription={
                "endpoint": subscription.endpoint,
                "keys": {
                    "p256dh": subscription.p256dh_key,
                    "auth": subscription.auth_key,
                },
            },
        )

    @staticmethod
    def _send_web_push(subscription, payload, private_key, subject) -> None:
        if not private_key:
            raise RuntimeError("Web Push VAPID private key is not configured")
        from pywebpush import webpush

        webpush(
            subscription_info=subscription,
            data=json.dumps(payload, separators=(",", ":")),
            vapid_private_key=private_key,
            vapid_claims={"sub": subject},
            ttl=86400,
            timeout=10,
        )

    @staticmethod
    def _status_code(exc: Exception) -> int | None:
        status_code = getattr(exc, "status_code", None)
        if isinstance(status_code, int):
            return status_code
        response = getattr(exc, "response", None)
        value = getattr(response, "status_code", None)
        return value if isinstance(value, int) else None


class _DeliverySnapshot:
    def __init__(self, *, delivery_id: str, payload: dict, subscription: dict):
        self.delivery_id = delivery_id
        self.payload = payload
        self.subscription = subscription
