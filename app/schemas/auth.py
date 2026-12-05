import re

from pydantic import BaseModel, Field, field_validator


def _normalize_phone(value: str) -> str:
    phone = re.sub(r"[\s()-]", "", value)
    if not re.fullmatch(r"\+[1-9]\d{7,14}", phone):
        raise ValueError("Phone number must use international E.164 format.")
    return phone


def _normalize_email(value: str) -> str:
    email = value.strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise ValueError("A valid email address is required.")
    return email


class RepBootstrapRequest(BaseModel):
    matric_number: str
    full_name: str
    email: str
    password: str
    phone: str
    department_name: str
    department_code: str | None = None

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        return _normalize_email(value)

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value: str) -> str:
        return _normalize_phone(value)


class DVAReconciliationRequest(BaseModel):
    provider_dva_id: int = Field(gt=0, strict=True)


class LookupMatricRequest(BaseModel):
    matric_number: str
    department_code: str
    department_id: str | None = None


class ClaimAccountRequest(BaseModel):
    matric_number: str
    department_code: str
    department_id: str | None = None
    email: str
    password: str
    phone: str
    dva_consent: bool

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        return _normalize_email(value)

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value: str) -> str:
        return _normalize_phone(value)


class LoginMatricRequest(BaseModel):
    matric_number: str
    password: str


class LoginRequest(BaseModel):
    email: str
    password: str

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        return _normalize_email(value)


class RefreshSessionRequest(BaseModel):
    refresh_token: str


class RosterRow(BaseModel):
    matric_number: str
    full_name: str


class RosterUploadRequest(BaseModel):
    department_code: str
    roster: list[RosterRow]


class RosterEntryUpdateRequest(BaseModel):
    matric_number: str = Field(min_length=1, max_length=64)
    full_name: str = Field(min_length=1, max_length=200)

    @field_validator("matric_number")
    @classmethod
    def normalize_matric_number(cls, value: str) -> str:
        normalized = value.strip().upper()
        if not normalized:
            raise ValueError("Student ID or matric number is required.")
        return normalized

    @field_validator("full_name")
    @classmethod
    def normalize_full_name(cls, value: str) -> str:
        normalized = " ".join(value.split())
        if not normalized:
            raise ValueError("Student name is required.")
        return normalized
