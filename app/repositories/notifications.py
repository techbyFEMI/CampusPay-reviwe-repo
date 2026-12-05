from datetime import datetime

from sqlalchemy import case, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.notifications import Notification, PushDelivery, PushSubscription


class NotificationRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def list_for_user(self, user_id: str, *, limit: int, offset: int):
        rows = await self.session.execute(
            select(Notification)
            .where(Notification.recipient_user_id == user_id)
            .order_by(Notification.created_at.desc(), Notification.notification_id.desc())
            .limit(limit)
            .offset(offset)
        )
        counts_result = await self.session.execute(
            select(
                func.count(Notification.notification_id),
                func.sum(case((Notification.read_at.is_(None), 1), else_=0)),
            ).where(Notification.recipient_user_id == user_id)
        )
        total, unread = counts_result.one()
        return rows.scalars().all(), int(total or 0), int(unread or 0)

    async def get_unread_count(self, user_id: str) -> int:
        result = await self.session.execute(
            select(func.count(Notification.notification_id)).where(
                Notification.recipient_user_id == user_id,
                Notification.read_at.is_(None),
            )
        )
        return int(result.scalar_one() or 0)

    async def get_for_user_for_update(
        self, notification_id: str, user_id: str
    ) -> Notification | None:
        result = await self.session.execute(
            select(Notification)
            .where(
                Notification.notification_id == notification_id,
                Notification.recipient_user_id == user_id,
            )
            .with_for_update()
        )
        return result.scalar_one_or_none()

    async def mark_all_read(self, user_id: str, read_at: datetime) -> int:
        result = await self.session.execute(
            update(Notification)
            .where(
                Notification.recipient_user_id == user_id,
                Notification.read_at.is_(None),
            )
            .values(read_at=read_at)
        )
        return int(result.rowcount or 0)

    async def get_subscription_by_endpoint(self, endpoint: str):
        result = await self.session.execute(
            select(PushSubscription)
            .where(PushSubscription.endpoint == endpoint)
            .with_for_update()
        )
        return result.scalar_one_or_none()

    async def get_subscription_for_user(self, subscription_id: str, user_id: str):
        result = await self.session.execute(
            select(PushSubscription)
            .where(
                PushSubscription.subscription_id == subscription_id,
                PushSubscription.user_id == user_id,
            )
            .with_for_update()
        )
        return result.scalar_one_or_none()

    async def cancel_queued_deliveries_for_subscription(self, subscription_id: str) -> None:
        await self.session.execute(
            update(PushDelivery)
            .where(
                PushDelivery.subscription_id == subscription_id,
                PushDelivery.status == "pending",
            )
            .values(status="expired", last_error="subscription_reassigned")
        )

    def add(self, item) -> None:
        self.session.add(item)

    async def fanout_batch(self, *, limit: int, now: datetime) -> int:
        notifications_result = await self.session.execute(
            select(Notification)
            .where(Notification.push_enqueued_at.is_(None))
            .order_by(Notification.created_at, Notification.notification_id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        notifications = notifications_result.scalars().all()
        for notification in notifications:
            subscriptions_result = await self.session.execute(
                select(PushSubscription).where(
                    PushSubscription.user_id == notification.recipient_user_id,
                    PushSubscription.active.is_(True),
                    PushSubscription.associated_at <= notification.created_at,
                    or_(
                        PushSubscription.expiration_at.is_(None),
                        PushSubscription.expiration_at > now,
                    ),
                )
            )
            for subscription in subscriptions_result.scalars().all():
                self.session.add(
                    PushDelivery(
                        notification_id=notification.notification_id,
                        subscription_id=subscription.subscription_id,
                        status="pending",
                        next_attempt_at=now,
                    )
                )
            notification.push_enqueued_at = now
        if notifications:
            await self.session.flush()
        return len(notifications)

    async def claim_delivery_batch(self, *, limit: int, now: datetime, lease_until: datetime):
        result = await self.session.execute(
            select(PushDelivery, Notification, PushSubscription)
            .join(Notification, Notification.notification_id == PushDelivery.notification_id)
            .join(
                PushSubscription,
                PushSubscription.subscription_id == PushDelivery.subscription_id,
            )
            .where(
                PushSubscription.active.is_(True),
                Notification.recipient_user_id == PushSubscription.user_id,
                or_(
                    PushSubscription.expiration_at.is_(None),
                    PushSubscription.expiration_at > now,
                ),
                PushDelivery.attempts < 8,
                (
                    ((PushDelivery.status == "pending") & (PushDelivery.next_attempt_at <= now))
                    | ((PushDelivery.status == "sending") & (PushDelivery.lease_until < now))
                ),
            )
            .order_by(PushDelivery.next_attempt_at, PushDelivery.delivery_id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        claimed = []
        for delivery, notification, subscription in result.all():
            delivery.status = "sending"
            delivery.attempts += 1
            delivery.lease_until = lease_until
            claimed.append((delivery, notification, subscription))
        return claimed
