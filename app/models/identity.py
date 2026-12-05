import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.enums import accstatus, approles, dva_provisioning_status, kycstat


class departments(Base):
    __tablename__ = "department"
    __table_args__ = (
        UniqueConstraint("code", "session_id", name="uq_department_code_session"),
    )

    department_id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    name: Mapped[str] = mapped_column(String)
    code: Mapped[str] = mapped_column(String, index=True)
    # Existing departments stay unassigned until an administrator classifies them.
    session_id: Mapped[str | None] = mapped_column(
        String, ForeignKey("department_sessions.session_id"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )


class DepartmentSession(Base):
    __tablename__ = "department_sessions"

    session_id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    name: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true", nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )


class rosters(Base):
    __tablename__ = "roster"

    roster_id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    department_id: Mapped[str] = mapped_column(
        String, ForeignKey("department.department_id"), index=True
    )
    matric_number: Mapped[str] = mapped_column(String, index=True)
    full_name: Mapped[str] = mapped_column(String)
    is_claimed: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )


class users(Base):
    __tablename__ = "user"

    user_id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    # Supabase Auth subject. This is also the canonical CampusPay user ID.
    matric_number: Mapped[str | None] = mapped_column(
        String, unique=True, index=True, nullable=True
    )
    department_id: Mapped[str | None] = mapped_column(
        String, ForeignKey("department.department_id"), nullable=True
    )
    role: Mapped[approles] = mapped_column(SAEnum(approles))
    full_name: Mapped[str] = mapped_column(String)
    email: Mapped[str | None] = mapped_column(String, unique=True, nullable=True)
    phone: Mapped[str | None] = mapped_column(String, unique=True, nullable=True)

    nin_verification_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    nin_verification_status: Mapped[kycstat | None] = mapped_column(
        SAEnum(kycstat), nullable=True
    )
    nin_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    nin_hmac: Mapped[str | None] = mapped_column(String(64), nullable=True)
    bvn_verification_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    bvn_verification_status: Mapped[kycstat | None] = mapped_column(
        SAEnum(kycstat), nullable=True
    )
    bvn_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    bvn_hmac: Mapped[str | None] = mapped_column(String(64), nullable=True)

    transaction_pin_hash: Mapped[str | None] = mapped_column(String, nullable=True)
    failed_pin_attempts: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    pin_locked_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    rep_location: Mapped[str | None] = mapped_column(String, nullable=True)
    rep_cover_image_url: Mapped[str | None] = mapped_column(String, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    last_active_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )


class accounts(Base):
    __tablename__ = "account"

    dva_id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    owner_user_id: Mapped[str] = mapped_column(
        String, ForeignKey("user.user_id"), unique=True, index=True
    )
    account_reference: Mapped[str] = mapped_column(
        Text, unique=True, default=lambda: str(uuid.uuid4())
    )
    provider_customer_code: Mapped[str | None] = mapped_column(String, unique=True, nullable=True)
    provider_dva_id: Mapped[str | None] = mapped_column(String, unique=True, nullable=True)
    bank_account_number: Mapped[str | None] = mapped_column(Text, nullable=True)
    bank_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[accstatus] = mapped_column(SAEnum(accstatus))
    dva_status: Mapped[dva_provisioning_status] = mapped_column(
        SAEnum(dva_provisioning_status, name="dva_provisioning_status"),
        default=dva_provisioning_status.pending,
        nullable=False,
    )
    provider_error: Mapped[str | None] = mapped_column(String, nullable=True)
    assigned_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
