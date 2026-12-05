from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException, Response

from app.api import dashboard
from app.schemas.wallet import TransactionItem, WalletResponse


@pytest.mark.asyncio
async def test_student_dashboard_returns_only_fields_needed_by_home(monkeypatch):
    wallet = WalletResponse(
        user_id="student-internal-id",
        role="Student",
        full_name="Student Name",
        balance_kobo=125_000,
        bank_account_number="0123456789",
        bank_name="Campus Bank",
        dva_status="assigned",
    )
    transaction = TransactionItem(
        type="credit",
        description="Wallet funding",
        student_name="Unneeded name",
        item_name="Unneeded item",
        amount_kobo=25_000,
        direction="+",
        status="completed",
        created_at="2026-11-04T12:00:00+00:00",
    )
    wallet_service = SimpleNamespace(
        get_wallet=AsyncMock(return_value=wallet),
        list_transactions=AsyncMock(return_value=[transaction]),
    )
    monkeypatch.setattr(dashboard, "WalletRepository", lambda _db: object())
    monkeypatch.setattr(dashboard, "WalletService", lambda _repo: wallet_service)
    monkeypatch.setattr(
        dashboard,
        "NotificationRepository",
        lambda _db: SimpleNamespace(get_unread_count=AsyncMock(return_value=3)),
    )
    response = Response()

    result = await dashboard.get_student_dashboard(
        response,
        auth_user={"user_id": "student-internal-id"},
        db=object(),
    )

    assert response.headers["Cache-Control"] == "private, no-store"
    assert result.model_dump() == {
        "wallet": {
            "full_name": "Student Name",
            "balance_kobo": 125_000,
            "bank_account_number": "0123456789",
            "bank_name": "Campus Bank",
        },
        "recent_transactions": [
            {
                "type": "credit",
                "description": "Wallet funding",
                "amount_kobo": 25_000,
                "direction": "+",
                "created_at": "2026-11-04T12:00:00+00:00",
            }
        ],
        "unread_count": 3,
    }


@pytest.mark.asyncio
async def test_student_dashboard_rejects_non_student_role(monkeypatch):
    wallet_service = SimpleNamespace(
        get_wallet=AsyncMock(
            return_value=WalletResponse(
                user_id="rep-internal-id",
                role="Rep",
                full_name="Rep Name",
                balance_kobo=0,
            )
        ),
        list_transactions=AsyncMock(),
    )
    monkeypatch.setattr(dashboard, "WalletRepository", lambda _db: object())
    monkeypatch.setattr(dashboard, "WalletService", lambda _repo: wallet_service)

    with pytest.raises(HTTPException) as exc_info:
        await dashboard.get_student_dashboard(
            Response(), auth_user={"user_id": "rep-internal-id"}, db=object()
        )

    assert exc_info.value.status_code == 403
    wallet_service.list_transactions.assert_not_awaited()
