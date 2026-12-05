import re

from pydantic import BaseModel, Field, field_validator


class ProfileResponse(BaseModel):
    user_id: str
    full_name: str
    email: str
    phone: str | None
    role: str
    has_transaction_pin: bool
    department_code: str | None = None
    department_name: str | None = None
    department_session: str | None = None


class SetPinRequest(BaseModel):
    pin: str
    current_pin: str | None = Field(default=None, pattern=r"^\d{4}$")

    @field_validator("pin")
    @classmethod
    def validate_pin(cls, v: str) -> str:
        pin = v.strip()
        if not re.fullmatch(r"\d{4}", pin):
            raise ValueError("Transaction PIN must be exactly 4 digits (numbers only).")
        return pin
