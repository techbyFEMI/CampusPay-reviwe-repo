import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.enums import approles, provisioningstat


class AccountProvisioning(Base):
    """Durable progress for linking a roster identity to Auth and CampusPay."""

    __tablename__ = "account_provisionings"
    __table_args__ = (
        UniqueConstraint("matric_number", name="uq_account_provisionings_matric"),
        UniqueConstraint("email", name="uq_account_provisionings_email"),
        UniqueConstraint("auth_user_id", name="uq_account_provisionings_auth_user"),
    )

    provisioning_id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    matric_number: Mapped[str] = mapped_column(String, nullable=False)
    department_id: Mapped[str] = mapped_column(
        String, ForeignKey("department.department_id"), nullable=False
    )
    role: Mapped[approles] = mapped_column(SAEnum(approles), nullable=False)
    full_name: Mapped[str] = mapped_column(String, nullable=False)
    email: Mapped[str] = mapped_column(String, nullable=False)
    phone: Mapped[str | None] = mapped_column(String, nullable=True)
    dva_consent: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    dva_consent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    dva_consent_version: Mapped[str | None] = mapped_column(String, nullable=True)
    auth_user_id: Mapped[str | None] = mapped_column(String, nullable=True)
    status: Mapped[provisioningstat] = mapped_column(
        SAEnum(provisioningstat, name="provisioningstat"),
        default=provisioningstat.pending,
        nullable=False,
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
