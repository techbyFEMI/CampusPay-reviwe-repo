from datetime import datetime

from pydantic import BaseModel, Field, field_validator

from app.schemas.auth import _normalize_email, _normalize_phone


class RepInvitationCreate(BaseModel):
    email: str

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        return _normalize_email(value)


class RepInvitationSummary(BaseModel):
    invitation_id: str
    email: str
    created_at: datetime
    expires_at: datetime
    accepted_at: datetime | None = None
    revoked_at: datetime | None = None
    last_sent_at: datetime | None = None


class RepInvitationComplete(BaseModel):
    token: str = Field(min_length=32, max_length=256)
    matric_number: str = Field(min_length=2, max_length=64)
    full_name: str = Field(min_length=3, max_length=160)
    password: str = Field(min_length=8, max_length=128)
    transaction_pin: str = Field(pattern=r"^\d{4}$")
    phone: str
    department_name: str = Field(min_length=2, max_length=120)
    department_code: str = Field(min_length=2, max_length=32)
    session_id: str = Field(min_length=1, max_length=64)

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value: str) -> str:
        return _normalize_phone(value)

    @field_validator("department_code")
    @classmethod
    def normalize_department_code(cls, value: str) -> str:
        code = value.strip().upper()
        if len(code) < 2:
            raise ValueError("Department code must contain at least two characters.")
        return code


class DepartmentSessionCreate(BaseModel):
    name: str = Field(min_length=2, max_length=80)

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        return value.strip().title()


class DepartmentSessionAssign(BaseModel):
    session_id: str = Field(min_length=1, max_length=64)
