from pydantic import BaseModel, Field, field_validator


class PlaceOrderRequest(BaseModel):
    rep_id: str
    product_id: str
    pin: str
    idempotency_key: str | None = None

    @field_validator("pin")
    @classmethod
    def validate_pin(cls, value: str) -> str:
        value = value.strip()
        if not value.isdigit() or len(value) != 4:
            raise ValueError("PIN must be exactly 4 digits")
        return value


class PlaceOrderResponse(BaseModel):
    order_id: str
    qr_token: str
    delivery_code: str | None
    item_price_kobo: int
    fee_kobo: int
    total_charge_kobo: int
    cashback_kobo: int = 0
    cashback_awarded: bool = False
    payment_status: str


class ScanQRRequest(BaseModel):
    qr_token: str


class DeliveryCodeRequest(BaseModel):
    delivery_code: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")


class PendingTransactionItem(BaseModel):
    order_id: str
    name: str
    item_price_kobo: int
    fee_kobo: int
    qr_token: str
    delivery_code: str | None = None
    payment_status: str
    delivery_status: str
    rep_id: str
    rep_name: str | None = None
    created_at: str


class RepOrderItem(BaseModel):
    order_id: str
    item_description: str
    item_price_kobo: int
    student_name: str
    student_matric: str | None = None
    created_at: str
    payment_status: str
    delivery_status: str
    delivered_at: str | None = None
