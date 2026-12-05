from pydantic import BaseModel, Field, StrictInt, model_validator

from app.models.enums import payoutmode


class PayoutQuoteRequest(BaseModel):
    mode: payoutmode
    amount_kobo: StrictInt | None = Field(default=None, gt=0)
    bank_code: str = Field(min_length=2, max_length=30)
    recipient_account_number: str = Field(pattern=r"^\d{10}$")

    @model_validator(mode="after")
    def validate_amount_for_mode(self):
        if self.mode == payoutmode.exact_amount and self.amount_kobo is None:
            raise ValueError("amount_kobo is required for exact_amount")
        if self.mode == payoutmode.withdraw_all and self.amount_kobo is not None:
            raise ValueError("amount_kobo must be omitted for withdraw_all")
        return self


class ReservePayoutRequest(PayoutQuoteRequest):
    pin: str = Field(pattern=r"^\d{4}$")
    confirmed_account_name: str = Field(min_length=1, max_length=160)
    confirmed_total_debit_kobo: StrictInt = Field(gt=0)
    idempotency_key: str = Field(min_length=8, max_length=200)


class FinalizePayoutRequest(BaseModel):
    otp: str = Field(pattern=r"^\d{4,8}$")


class PayoutEstimateResponse(BaseModel):
    principal_kobo: int
    transfer_fee_kobo: int
    stamp_duty_kobo: int
    total_debit_kobo: int
    remaining_balance_kobo: int
    recipient_name: str
    recipient_bank_name: str
    recipient_account_last4: str
    confirmation_required: bool = True


class BankItem(BaseModel):
    name: str
    code: str


class PayoutQuoteResponse(BaseModel):
    payout_id: str
    provider_reference: str
    mode: payoutmode
    principal_kobo: int
    transfer_fee_kobo: int
    stamp_duty_kobo: int
    total_debit_kobo: int
    remaining_balance_kobo: int
    recipient_name: str
    recipient_bank_name: str
    recipient_account_last4: str
    status: str
    requires_admin_approval: bool = False
    failure_reason: str | None = None
