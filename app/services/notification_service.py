import uuid
from datetime import datetime, timezone

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.notifications import Notification, PushSubscription
from app.repositories.notifications import NotificationRepository
from app.schemas.notifications import (
    NotificationItem,
    NotificationListResponse,
    PushSubscriptionRequest,
    PushSubscriptionResponse,
)
from app.services.errors import NotificationNotFoundError


class NotificationService:
    """Persist user notifications and manage per-browser push subscriptions."""

    def __init__(self, session: AsyncSession, repository: NotificationRepository | None = None):
        self.session = session
        self.repository = repository or NotificationRepository(session)

    def create(
        self,
        *,
        recipient_user_id: str,
        event_key: str,
        event_type: str,
        title: str,
        body: str,
        data: dict | None = None,
    ) -> Notification:
        notification = Notification(
            recipient_user_id=recipient_user_id,
            event_key=event_key,
            event_type=event_type,
            title=title,
            body=body,
            data=data,
        )
        self.repository.add(notification)
        return notification

    async def list_notifications(
        self, user_id: str, *, limit: int, offset: int
    ) -> NotificationListResponse:
        rows, total, unread_count = await self.repository.list_for_user(
            user_id, limit=limit, offset=offset
        )
        return NotificationListResponse(
            notifications=[
                NotificationItem(
                    notification_id=row.notification_id,
                    event_type=row.event_type,
                    title=row.title,
                    body=row.body,
                    data=row.data,
                    created_at=row.created_at,
                    read_at=row.read_at,
                )
                for row in rows
            ],
            total=total,
            unread_count=unread_count,
            limit=limit,
            offset=offset,
        )

    async def mark_read(self, user_id: str, notification_id: str) -> None:
        notification = await self.repository.get_for_user_for_update(
            notification_id, user_id
        )
        if notification is None:
            raise NotificationNotFoundError("Notification not found")
        if notification.read_at is None:
            notification.read_at = datetime.now(timezone.utc)
            await self.session.commit()

    async def mark_all_read(self, user_id: str) -> int:
        count = await self.repository.mark_all_read(user_id, datetime.now(timezone.utc))
        if count:
            await self.session.commit()
        return count

    async def register_subscription(
        self, user_id: str, request: PushSubscriptionRequest
    ) -> PushSubscriptionResponse:
        endpoint = str(request.endpoint)
        subscription = await self.repository.get_subscription_by_endpoint(endpoint)
        expiration_at = (
            datetime.fromtimestamp(request.expiration_time / 1000, tz=timezone.utc)
            if request.expiration_time is not None
            else None
        )
        if subscription is not None and (
            subscription.user_id != user_id or not subscription.active
        ):
            await self.repository.cancel_queued_deliveries_for_subscription(
                subscription.subscription_id
            )
            subscription.associated_at = datetime.now(timezone.utc)
        if subscription is None:
            subscription = PushSubscription(
                subscription_id=str(uuid.uuid4()),
                user_id=user_id,
                endpoint=endpoint,
                p256dh_key=request.keys.p256dh,
                auth_key=request.keys.auth,
                expiration_at=expiration_at,
                active=True,
            )
            self.repository.add(subscription)
            try:
                await self.session.commit()
            except IntegrityError:
                await self.session.rollback()
                subscription = await self.repository.get_subscription_by_endpoint(endpoint)
                if subscription is None:
                    raise
                self._update_subscription(
                    subscription, user_id, request, expiration_at
                )
                await self.session.commit()
        else:
            self._update_subscription(subscription, user_id, request, expiration_at)
            await self.session.commit()
        return PushSubscriptionResponse(subscription_id=subscription.subscription_id)

    async def remove_subscription(self, user_id: str, subscription_id: str) -> None:
        subscription = await self.repository.get_subscription_for_user(
            subscription_id, user_id
        )
        if subscription is None:
            raise NotificationNotFoundError("Push subscription not found")
        subscription.active = False
        await self.repository.cancel_queued_deliveries_for_subscription(
            subscription.subscription_id
        )
        await self.session.commit()

    @staticmethod
    def _update_subscription(subscription, user_id, request, expiration_at) -> None:
        subscription.user_id = user_id
        subscription.p256dh_key = request.keys.p256dh
        subscription.auth_key = request.keys.auth
        subscription.expiration_at = expiration_at
        subscription.active = True
        subscription.updated_at = datetime.now(timezone.utc)
