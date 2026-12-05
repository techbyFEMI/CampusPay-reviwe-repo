from pydantic import BaseModel


class WalletResponse(BaseModel):
    user_id: str
    role: str
    full_name: str
    balance_kobo: int
    bank_account_number: str | None = None
    bank_name: str | None = None
    dva_status: str | None = None


class TransactionItem(BaseModel):
    type: str
    description: str
    student_name: str | None = None
    item_name: str | None = None
    amount_kobo: int
    direction: str
    status: str
    created_at: str
