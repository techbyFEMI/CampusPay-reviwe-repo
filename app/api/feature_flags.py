from typing import Annotated, Never

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import get_current_user
from app.repositories.feature_flags import FeatureFlagRepository
from app.repositories.user import UserRepository
from app.schemas.feature_flags import (
    CashbackFlagAuditItem,
    CashbackFlagResponse,
    CashbackFlagUpdate,
)
from app.services.errors import AccessDeniedError, UserNotFoundError
from app.services.feature_flag_service import FeatureFlagService


router = APIRouter(prefix="/api/admin/feature-flags", tags=["admin feature flags"])


def _service(db: AsyncSession) -> FeatureFlagService:
    return FeatureFlagService(
        session=db,
        flag_repository=FeatureFlagRepository(db),
        user_repository=UserRepository(db),
    )


def _raise_access_error(exc: Exception) -> Never:
    if isinstance(exc, AccessDeniedError):
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if isinstance(exc, UserNotFoundError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    raise exc


@router.get("/cashback", response_model=CashbackFlagResponse)
async def get_cashback_flag(
    auth_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> CashbackFlagResponse:
    try:
        return await _service(db).get_cashback_flag(auth_user["user_id"])
    except (AccessDeniedError, UserNotFoundError) as exc:
        _raise_access_error(exc)


@router.put("/cashback", response_model=CashbackFlagResponse)
async def set_cashback_flag(
    body: CashbackFlagUpdate,
    auth_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> CashbackFlagResponse:
    try:
        return await _service(db).set_cashback_flag(
            actor_user_id=auth_user["user_id"],
            enabled=body.enabled,
            reason=body.reason,
        )
    except (AccessDeniedError, UserNotFoundError) as exc:
        _raise_access_error(exc)


@router.get("/cashback/audit", response_model=list[CashbackFlagAuditItem])
async def get_cashback_audit(
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    auth_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[CashbackFlagAuditItem]:
    try:
        return await _service(db).list_cashback_audit(
            actor_user_id=auth_user["user_id"], limit=limit, offset=offset
        )
    except (AccessDeniedError, UserNotFoundError) as exc:
        _raise_access_error(exc)
