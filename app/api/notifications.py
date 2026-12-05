"""Authenticated notification inbox and browser push-subscription endpoints."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.core.security import get_current_user
from app.schemas.notifications import (
    MarkAllReadResponse,
    NotificationListResponse,
    PushConfigResponse,
    PushSubscriptionRequest,
    PushSubscriptionResponse,
)
from app.services.errors import NotificationNotFoundError
from app.services.notification_service import NotificationService


router = APIRouter(prefix="/api/notifications", tags=["notifications"])


def _service(db: AsyncSession) -> NotificationService:
    return NotificationService(db)


@router.get("", response_model=NotificationListResponse)
async def list_notifications(
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    auth_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> NotificationListResponse:
    return await _service(db).list_notifications(
        auth_user["user_id"], limit=limit, offset=offset
    )


@router.post("/{notification_id}/read", status_code=status.HTTP_204_NO_CONTENT)
async def mark_notification_read(
    notification_id: str,
    auth_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Response:
    try:
        await _service(db).mark_read(auth_user["user_id"], notification_id)
    except NotificationNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/read-all", response_model=MarkAllReadResponse)
async def mark_all_notifications_read(
    auth_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> MarkAllReadResponse:
    count = await _service(db).mark_all_read(auth_user["user_id"])
    return MarkAllReadResponse(updated_count=count)


@router.get("/push-config", response_model=PushConfigResponse)
async def get_push_config(
    auth_user: dict = Depends(get_current_user),
) -> PushConfigResponse:
    del auth_user
    enabled = bool(
        settings.WEB_PUSH_VAPID_PUBLIC_KEY
        and settings.WEB_PUSH_VAPID_PRIVATE_KEY
    )
    return PushConfigResponse(
        enabled=enabled,
        public_key=settings.WEB_PUSH_VAPID_PUBLIC_KEY if enabled else None,
    )


@router.put("/subscriptions", response_model=PushSubscriptionResponse)
async def register_push_subscription(
    body: PushSubscriptionRequest,
    auth_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> PushSubscriptionResponse:
    if not (
        settings.WEB_PUSH_VAPID_PUBLIC_KEY
        and settings.WEB_PUSH_VAPID_PRIVATE_KEY
    ):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Browser push is not configured",
        )
    return await _service(db).register_subscription(auth_user["user_id"], body)


@router.delete("/subscriptions/{subscription_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_push_subscription(
    subscription_id: str,
    auth_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Response:
    try:
        await _service(db).remove_subscription(auth_user["user_id"], subscription_id)
    except NotificationNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
