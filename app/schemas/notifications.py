from datetime import datetime

from pydantic import BaseModel, Field, HttpUrl, field_validator


class NotificationItem(BaseModel):
    notification_id: str
    event_type: str
    title: str
    body: str
    data: dict | None = None
    created_at: datetime
    read_at: datetime | None = None


class NotificationListResponse(BaseModel):
    notifications: list[NotificationItem]
    total: int
    unread_count: int
    limit: int
    offset: int


class PushKeys(BaseModel):
    p256dh: str = Field(min_length=16, max_length=256)
    auth: str = Field(min_length=8, max_length=128)


class PushSubscriptionRequest(BaseModel):
    endpoint: HttpUrl
    keys: PushKeys
    expiration_time: int | None = Field(default=None, ge=0)

    @field_validator("endpoint")
    @classmethod
    def require_https_endpoint(cls, value: HttpUrl) -> HttpUrl:
        if value.scheme != "https":
            raise ValueError("Push subscription endpoint must use HTTPS")
        host = (value.host or "").lower().rstrip(".")
        allowed = (
            host == "fcm.googleapis.com"
            or host == "web.push.apple.com"
            or host.endswith(".push.services.mozilla.com")
            or host == "push.services.mozilla.com"
            or host == "notify.windows.com"
            or host.endswith(".notify.windows.com")
        )
        if not allowed:
            raise ValueError("Push subscription endpoint host is not supported")
        return value


class PushSubscriptionResponse(BaseModel):
    subscription_id: str
    active: bool = True


class PushConfigResponse(BaseModel):
    enabled: bool
    public_key: str | None


class MarkAllReadResponse(BaseModel):
    updated_count: int
