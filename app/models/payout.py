"""Rep payout request and provider lifecycle snapshot."""

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.enums import payoutmode, payoutstatus


class RepPayout(Base):
    __tablename__ = "rep_payouts"
    __table_args__ = (
        CheckConstraint("principal_kobo > 0", name="ck_rep_payout_principal_positive"),
        CheckConstraint(
            "transfer_fee_kobo >= 0 AND stamp_duty_kobo >= 0",
            name="ck_rep_payout_costs_non_negative",
        ),
        CheckConstraint(
            "total_debit_kobo = principal_kobo + transfer_fee_kobo + stamp_duty_kobo",
            name="ck_rep_payout_total_matches_components",
        ),
        UniqueConstraint("provider_reference", name="uq_rep_payout_provider_reference"),
    )

    payout_id: Mapped[str] = mapped_column(
        String, primary_key=True, default=lambda: str(uuid.uuid4())
    )
    rep_id: Mapped[str] = mapped_column(
        String, ForeignKey("user.user_id"), nullable=False, index=True
    )
    available_account_id: Mapped[str] = mapped_column(
        String, ForeignKey("ledger_accounts.account_id"), nullable=False
    )
    in_progress_account_id: Mapped[str] = mapped_column(
        String, ForeignKey("ledger_accounts.account_id"), nullable=False
    )
    provider_reference: Mapped[str] = mapped_column(String(50), nullable=False)
    recipient_code: Mapped[str] = mapped_column(String, nullable=False)
    recipient_name: Mapped[str] = mapped_column(String, nullable=False)
    recipient_bank_name: Mapped[str] = mapped_column(String, nullable=False)
    recipient_account_last4: Mapped[str] = mapped_column(String(4), nullable=False)
    mode: Mapped[payoutmode] = mapped_column(SAEnum(payoutmode), nullable=False)
    principal_kobo: Mapped[int] = mapped_column(BigInteger, nullable=False)
    transfer_fee_kobo: Mapped[int] = mapped_column(BigInteger, nullable=False)
    stamp_duty_kobo: Mapped[int] = mapped_column(BigInteger, nullable=False)
    total_debit_kobo: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[payoutstatus] = mapped_column(
        SAEnum(payoutstatus),
        default=payoutstatus.reserved,
        server_default=payoutstatus.reserved.value,
        nullable=False,
    )
    provider_dispatch_state: Mapped[str] = mapped_column(
        String(20), default="ready", server_default="ready", nullable=False
    )
    provider_transfer_code: Mapped[str | None] = mapped_column(String, nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )
    resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
