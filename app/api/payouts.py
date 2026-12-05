"""Rep payouts and operator-assisted Paystack transfer approvals."""

import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.admin import require_admin
from app.core.database import get_db
from app.core.security import get_current_user
from app.models.enums import payoutstatus
from app.models.identity import users
from app.models.payout import RepPayout
from app.providers.paystack.transfers import (
    PaystackTransferOutcomeUnknownError,
    PaystackTransferRejectedError,
    PaystackTransfersClient,
)
from app.repositories.idempotency import IdempotencyRepository
from app.repositories.ledger import LedgerRepository
from app.repositories.payouts import PayoutRepository
from app.repositories.user import UserRepository
from app.schemas.payouts import (
    BankItem,
    FinalizePayoutRequest,
    PayoutEstimateResponse,
    PayoutQuoteRequest,
    PayoutQuoteResponse,
    ReservePayoutRequest,
)
from app.services.errors import (
    AccessDeniedError,
    InsufficientRepProceedsError,
    InvalidTransactionPinError,
    PayoutConfirmationMismatchError,
    PayoutIdempotencyConflictError,
    PayoutNotFoundError,
    PayoutRequestInProgressError,
    UserNotFoundError,
)
from app.services.payout_service import PayoutService
from app.services.payout_workflow_service import PayoutWorkflowService


logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/payouts", tags=["rep payouts"])
admin_router = APIRouter(prefix="/api/admin/payouts", tags=["admin payouts"])


def _workflow(db: AsyncSession) -> PayoutWorkflowService:
    payout_repository = PayoutRepository(db)
    idempotency_repository = IdempotencyRepository(db)
    ledger_repository = LedgerRepository(db)
    user_repository = UserRepository(db)
    payout_service = PayoutService(
        session=db,
        payout_repository=payout_repository,
        idempotency_repository=idempotency_repository,
        ledger_repository=ledger_repository,
        user_repository=user_repository,
    )
    return PayoutWorkflowService(
        payout_service=payout_service,
        provider=PaystackTransfersClient(),
        payout_repository=payout_repository,
        idempotency_repository=idempotency_repository,
        ledger_repository=ledger_repository,
        user_repository=user_repository,
    )


@admin_router.get("")
async def list_admin_payouts(
    _admin: users = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
    status: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=200),
):
    query = select(RepPayout, users.full_name, users.email, users.matric_number).join(
        users, users.user_id == RepPayout.rep_id
    )
    if status:
        try:
            payout_status = payoutstatus(status)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Unknown payout status.") from exc
        query = query.where(RepPayout.status == payout_status)
    rows = (await db.execute(query.order_by(RepPayout.created_at.desc()).limit(limit))).all()
    return [{
        "payout_id": payout.payout_id,
        "rep_id": payout.rep_id,
        "rep_name": full_name,
        "rep_email": email,
        "rep_matric_number": matric_number,
        "provider_reference": payout.provider_reference,
        "recipient_name": payout.recipient_name,
        "recipient_bank_name": payout.recipient_bank_name,
        "recipient_account_last4": payout.recipient_account_last4,
        "principal_kobo": payout.principal_kobo,
        "transfer_fee_kobo": payout.transfer_fee_kobo,
        "stamp_duty_kobo": payout.stamp_duty_kobo,
        "total_debit_kobo": payout.total_debit_kobo,
        "status": payout.status.value,
        "requires_admin_approval": payout.status == payoutstatus.pending and bool(payout.provider_transfer_code),
        "failure_reason": payout.failure_reason,
        "created_at": payout.created_at,
        "resolved_at": payout.resolved_at,
    } for payout, full_name, email, matric_number in rows]


def _raise_payout_error(exc: Exception) -> None:
    if isinstance(exc, UserNotFoundError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, PayoutNotFoundError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, AccessDeniedError):
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if isinstance(
        exc,
        (
            InsufficientRepProceedsError,
            PayoutConfirmationMismatchError,
            PayoutIdempotencyConflictError,
            PayoutRequestInProgressError,
            InvalidTransactionPinError,
        ),
    ):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(exc, PaystackTransferRejectedError):
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if isinstance(exc, PaystackTransferOutcomeUnknownError):
        raise HTTPException(
            status_code=502,
            detail="Paystack did not return a conclusive result. Retry using the same idempotency key.",
        ) from exc
    raise exc


@router.get("/banks", response_model=list[BankItem])
async def list_supported_banks(
    auth_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    del auth_user
    try:
        banks = await _workflow(db).list_banks()
        return [BankItem(name=bank.name, code=bank.code) for bank in banks]
    except (PaystackTransferOutcomeUnknownError, PaystackTransferRejectedError) as exc:
        _raise_payout_error(exc)


@router.post("/quote", response_model=PayoutEstimateResponse)
async def quote_payout(
    body: PayoutQuoteRequest,
    auth_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        return await _workflow(db).quote(auth_user["user_id"], body)
    except Exception as exc:
        _raise_payout_error(exc)


@router.get("/balance")
async def get_payout_balance(
    auth_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        return await _workflow(db).payout_balance(auth_user["user_id"])
    except Exception as exc:
        _raise_payout_error(exc)


@router.post("", response_model=PayoutQuoteResponse, status_code=201)
async def request_payout(
    body: ReservePayoutRequest,
    auth_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        return await _workflow(db).request_payout(auth_user["user_id"], body)
    except Exception as exc:
        _raise_payout_error(exc)


@router.get("/{payout_id}", response_model=PayoutQuoteResponse)
async def get_payout(
    payout_id: str,
    auth_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        return await _workflow(db).payout_service.get_payout_for_rep(
            payout_id, auth_user["user_id"]
        )
    except Exception as exc:
        _raise_payout_error(exc)


@admin_router.post("/{payout_id}/finalize", response_model=dict)
async def finalize_payout(
    payout_id: str,
    body: FinalizePayoutRequest,
    auth_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        return await _workflow(db).finalize_otp(
            admin_id=auth_user["user_id"], payout_id=payout_id, otp=body.otp
        )
    except Exception as exc:
        _raise_payout_error(exc)


@admin_router.post("/{payout_id}/reconcile", response_model=dict)
async def reconcile_payout(
    payout_id: str,
    auth_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        result = await _workflow(db).reconcile_reviewed_payout(
            admin_id=auth_user["user_id"], payout_id=payout_id
        )
        logger.info(
            "Admin reconciled payout against Paystack verification: admin_id=%s payout_id=%s result=%s status=%s verified_amount_kobo=%s verified_fee_kobo=%s",
            auth_user["user_id"], payout_id, result.get("result"), result.get("status"),
            result.get("verified_amount_kobo"), result.get("verified_fee_kobo"),
        )
        return result
    except Exception as exc:
        _raise_payout_error(exc)
