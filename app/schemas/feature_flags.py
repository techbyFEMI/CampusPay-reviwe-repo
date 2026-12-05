from datetime import datetime

from pydantic import BaseModel, Field


class CashbackFlagUpdate(BaseModel):
    enabled: bool
    reason: str = Field(min_length=8, max_length=500)


class CashbackFlagResponse(BaseModel):
    flag_key: str = "cashback"
    enabled: bool
    version: int
    updated_by: str | None = None
    updated_at: datetime | None = None


class CashbackFlagAuditItem(BaseModel):
    audit_id: str
    flag_key: str
    previous_enabled: bool | None
    enabled: bool
    version: int
    changed_by: str
    reason: str
    changed_at: datetime
