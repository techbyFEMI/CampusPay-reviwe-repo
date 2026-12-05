from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.rate_limiter import order_rate_limiter, scan_rate_limiter
from app.core.security import get_current_user
from app.schemas.orders import (
    DeliveryCodeRequest,
    PendingTransactionItem,
    PlaceOrderRequest,
    PlaceOrderResponse,
    RepOrderItem,
    ScanQRRequest,
)

from app.repositories.user import UserRepository
from app.repositories.orders import OrderRepository
from app.repositories.ledger import LedgerRepository
from app.repositories.wallet import WalletRepository
from app.services.order_service import OrderService
from app.services.errors import (
    AccessDeniedError,
    InsufficientWalletBalanceError,
    IdempotencyConflictError,
    InvalidDeliveryCodeError,
    InvalidQRTokenError,
    InvalidOrderStateError,
    InvalidTransactionPinError,
    LedgerBalanceMismatchError,
    OrderNotFoundError,
    ProductNotFoundError,
    UserNotFoundError,
)


router = APIRouter(prefix="/api/orders", tags=["orders"])
rep_router = APIRouter(prefix="/api/rep", tags=["orders"])


def _order_service(db: AsyncSession) -> OrderService:
    return OrderService(
        session=db,
        order_repository=OrderRepository(db),
        user_repository=UserRepository(db),
        wallet_repository=WalletRepository(db),
        ledger_repository=LedgerRepository(db),
    )


@router.post(
    "",
    response_model=PlaceOrderResponse,
    status_code=201,
    dependencies=[Depends(order_rate_limiter)],
)
async def place_order(
    body: PlaceOrderRequest,
    request: Request,
    auth_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    service = _order_service(db)
    key = body.idempotency_key or request.headers.get("X-Idempotency-Key")
    try:
        return await service.place_order(
            student_id=auth_user["user_id"],
            rep_id=body.rep_id,
            product_id=body.product_id,
            pin=body.pin,
            idempotency_key=key,
        )
    except UserNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ProductNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except AccessDeniedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except InvalidTransactionPinError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except IdempotencyConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except InsufficientWalletBalanceError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except LedgerBalanceMismatchError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except InvalidOrderStateError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{order_id}/scan", status_code=200, dependencies=[Depends(scan_rate_limiter)])
async def scan_order_qr(
    order_id: str,
    body: ScanQRRequest,
    auth_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    service = _order_service(db)
    try:
        return await service.confirm_delivery(
            order_id=order_id,
            qr_token=body.qr_token,
            rep_id=auth_user["user_id"],
        )
    except InvalidQRTokenError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except OrderNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Order not found") from exc
    except AccessDeniedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except InvalidOrderStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@rep_router.post("/scan", status_code=200, dependencies=[Depends(scan_rate_limiter)])
async def scan_any_qr(
    body: ScanQRRequest,
    auth_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Confirm delivery by scanning a QR code without knowing the order_id first.

    The order is resolved from the signed token itself, so the rep can point
    their scanner at any student's QR without selecting the order beforehand.
    """
    service = _order_service(db)
    try:
        return await service.scan_and_confirm_delivery(
            qr_token=body.qr_token,
            rep_id=auth_user["user_id"],
        )
    except InvalidQRTokenError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except OrderNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Order not found") from exc
    except AccessDeniedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except InvalidOrderStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@rep_router.post(
    "/orders/{order_id}/confirm-code",
    status_code=200,
    dependencies=[Depends(scan_rate_limiter)],
)
async def confirm_delivery_by_code(
    order_id: str,
    body: DeliveryCodeRequest,
    auth_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Confirm delivery using the student's 6-digit fallback code.

    Use when QR scanning is not available. The rep selects the student from
    their order list, the student reads their code from the app, and the rep
    types it here.
    """
    service = _order_service(db)
    try:
        return await service.confirm_delivery_by_code(
            order_id=order_id,
            delivery_code=body.delivery_code,
            rep_id=auth_user["user_id"],
        )
    except InvalidDeliveryCodeError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except OrderNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Order not found") from exc
    except AccessDeniedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except InvalidOrderStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@rep_router.get("/orders", response_model=list[RepOrderItem])
@router.get("/rep", response_model=list[RepOrderItem])
async def get_rep_orders(
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    auth_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    service = _order_service(db)
    try:
        return await service.list_rep_orders(
            rep_id=auth_user["user_id"],
            limit=limit,
            offset=offset,
        )
    except UserNotFoundError as exc:
        raise HTTPException(status_code=404, detail="User not found") from exc
    except AccessDeniedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.get("/pending", response_model=list[PendingTransactionItem])
async def get_pending_transactions(
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    auth_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    service = _order_service(db)
    try:
        return await service.list_pending_delivery(
            student_id=auth_user["user_id"],
            offset=offset,
            limit=limit,
        )
    except UserNotFoundError as exc:
        raise HTTPException(status_code=404, detail="User not found") from exc
