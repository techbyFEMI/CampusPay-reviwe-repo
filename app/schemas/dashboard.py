from pydantic import BaseModel


class StudentDashboardWallet(BaseModel):
    full_name: str
    balance_kobo: int
    bank_account_number: str | None = None
    bank_name: str | None = None


class StudentDashboardTransaction(BaseModel):
    type: str
    description: str
    amount_kobo: int
    direction: str
    created_at: str


class StudentDashboardResponse(BaseModel):
    wallet: StudentDashboardWallet
    recent_transactions: list[StudentDashboardTransaction]
    unread_count: int
