from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator


SUPPORT_CATEGORIES = (
    "payments",
    "wallet",
    "account_access",
    "orders_and_vendors",
    "app_issue",
    "other",
)


class SupportTicketCreate(BaseModel):
    ticket_type: Literal["complaint", "suggestion"]
    category: str | None = None
    message: str = Field(min_length=10, max_length=4000)

    @model_validator(mode="after")
    def validate_category(self):
        if self.ticket_type == "complaint" and self.category not in SUPPORT_CATEGORIES:
            raise ValueError("Choose a category for your complaint.")
        if self.ticket_type == "suggestion" and self.category is not None:
            raise ValueError("Suggestions do not use a complaint category.")
        if not self.message.strip():
            raise ValueError("Enter a message before submitting.")
        self.message = self.message.strip()
        return self


class SupportTicketStatusUpdate(BaseModel):
    status: Literal["in_progress", "resolved"]


class SupportTicketItem(BaseModel):
    ticket_id: str
    ticket_type: Literal["complaint", "suggestion"]
    category: str | None
    message: str
    status: Literal["new", "in_progress", "resolved"]
    created_at: datetime
    updated_at: datetime


class SupportTicketAdminItem(SupportTicketItem):
    user_id: str
    full_name: str
    email: str | None
    matric_number: str | None


class SupportTicketCreated(BaseModel):
    ticket_id: str
    reference: str
    status: Literal["new"]
    email_sent: bool
