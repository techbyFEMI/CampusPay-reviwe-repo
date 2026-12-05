"""Rep product counts and roster-based purchase analytics endpoints."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.rate_limiter import analytics_rate_limiter
from app.core.security import get_current_user
from app.repositories.rep_analytics import RepAnalyticsRepository
from app.repositories.user import UserRepository
from app.schemas.rep_analytics import (
    ProductAnalyticsFilter,
    RepProductAnalyticsResponse,
    RepProductListResponse,
)
from app.services.errors import (
    AccessDeniedError,
    ProductNotFoundError,
    UserDepartmentNotFoundError,
    UserNotFoundError,
)
from app.services.rep_analytics_service import RepAnalyticsService


router = APIRouter(prefix="/api/rep/products", tags=["rep product analytics"])


def _service(db: AsyncSession) -> RepAnalyticsService:
    return RepAnalyticsService(
        analytics_repository=RepAnalyticsRepository(db),
        user_repository=UserRepository(db),
    )


def _raise_analytics_error(exc: Exception) -> None:
    if isinstance(exc, (ProductNotFoundError, UserNotFoundError)):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, AccessDeniedError):
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if isinstance(exc, UserDepartmentNotFoundError):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    raise exc


@router.get(
    "",
    response_model=RepProductListResponse,
    dependencies=[Depends(analytics_rate_limiter)],
)
async def list_rep_products(
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    auth_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> RepProductListResponse:
    try:
        return await _service(db).list_products(
            auth_user["user_id"], limit=limit, offset=offset
        )
    except (
        AccessDeniedError,
        ProductNotFoundError,
        UserDepartmentNotFoundError,
        UserNotFoundError,
    ) as exc:
        _raise_analytics_error(exc)


@router.get(
    "/{product_id}/analytics",
    response_model=RepProductAnalyticsResponse,
    dependencies=[Depends(analytics_rate_limiter)],
)
async def get_product_analytics(
    product_id: str,
    status: ProductAnalyticsFilter = Query(default=ProductAnalyticsFilter.all),
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    auth_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> RepProductAnalyticsResponse:
    try:
        return await _service(db).get_product_analytics(
            auth_user["user_id"],
            product_id,
            status_filter=status,
            limit=limit,
            offset=offset,
        )
    except (
        AccessDeniedError,
        ProductNotFoundError,
        UserDepartmentNotFoundError,
        UserNotFoundError,
    ) as exc:
        _raise_analytics_error(exc)
