"""Aggregated data required to render the student home screen."""

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import get_current_user
from app.repositories.notifications import NotificationRepository
from app.repositories.wallet import WalletRepository
from app.schemas.dashboard import (
    StudentDashboardResponse,
    StudentDashboardTransaction,
    StudentDashboardWallet,
)
from app.services.errors import UserNotFoundError
from app.services.wallet_service import WalletService


router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])


@router.get("/student", response_model=StudentDashboardResponse)
async def get_student_dashboard(
    response: Response,
    auth_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> StudentDashboardResponse:
    response.headers["Cache-Control"] = "private, no-store"
    wallet_service = WalletService(WalletRepository(db))
    try:
        wallet = await wallet_service.get_wallet(auth_user["user_id"])
    except UserNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    if wallet.role != "Student":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Student dashboard is only available to student accounts.",
        )

    recent_transactions = await wallet_service.list_transactions(
        user_id=auth_user["user_id"], limit=4, offset=0
    )
    unread_count = await NotificationRepository(db).get_unread_count(
        auth_user["user_id"]
    )
    return StudentDashboardResponse(
        wallet=StudentDashboardWallet(
            full_name=wallet.full_name,
            balance_kobo=wallet.balance_kobo,
            bank_account_number=wallet.bank_account_number,
            bank_name=wallet.bank_name,
        ),
        recent_transactions=[
            StudentDashboardTransaction(
                type=transaction.type,
                description=transaction.description,
                amount_kobo=transaction.amount_kobo,
                direction=transaction.direction,
                created_at=transaction.created_at,
            )
            for transaction in recent_transactions
        ],
        unread_count=unread_count,
    )
