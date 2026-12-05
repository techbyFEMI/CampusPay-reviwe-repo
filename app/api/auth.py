import logging
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Query, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import or_, update
from sqlalchemy.ext.asyncio import AsyncSession
from app.models.enums import approles
from app.models.identity import users

from app.core.config import settings
from app.core.database import get_db
from app.core.rate_limiter import (
    claim_rate_limiter,
    login_rate_limiter,
    lookup_rate_limiter,
)
from app.core.security import get_current_user
from app.dependencies.auth import (
    get_auth_session_service,
    get_dva_reconciliation_service,
    get_provisioning_reconciliation_service,
    get_roster_service,
    get_student_claim_service,
)
from app.schemas.auth import (
    ClaimAccountRequest,
    DVAReconciliationRequest,
    LookupMatricRequest,
    LoginMatricRequest,
    LoginRequest,
    RefreshSessionRequest,
    RosterEntryUpdateRequest,
    RosterUploadRequest,
)
from app.services.auth.session_service import SupabaseSessionService
from app.services.errors import AccessDeniedError, UserNotFoundError
from app.services.dva_reconciliation_service import DVAReconciliationError
from app.services.supabase_auth import SupabaseAuthError
from app.tasks.dva import process_dva_assignment


logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/auth", tags=["auth"])
bearer = HTTPBearer()
ACTIVITY_WRITE_INTERVAL = timedelta(minutes=15)


def _verify_bootstrap_secret(x_admin_secret: str | None = Header(default=None)) -> None:
    configured = settings.ADMIN_BOOTSTRAP_SECRET
    if not configured:
        raise HTTPException(
            status_code=503,
            detail="Bootstrap endpoint is disabled: ADMIN_BOOTSTRAP_SECRET is not configured.",
        )
    if not x_admin_secret or not secrets.compare_digest(x_admin_secret, configured):
        raise HTTPException(
            status_code=403, detail="Invalid or missing X-Admin-Secret header."
        )


@router.get("/departments")
async def list_departments(
    response: Response,
    if_none_match: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
):
    try:
        department_data, etag = await get_roster_service(db).list_departments()
    except Exception as exc:
        logger.exception("list_departments_failed")
        raise HTTPException(status_code=500, detail="Failed to fetch departments") from exc

    quoted_etag = f'"{etag}"'
    if if_none_match and if_none_match.strip() in (etag, quoted_etag):
        return Response(status_code=304)
    response.headers["ETag"] = quoted_etag
    response.headers["Cache-Control"] = "public, max-age=300, stale-while-revalidate=60"
    return department_data


@router.post("/bootstrap-rep", status_code=410)
async def bootstrap_rep_account():
    raise HTTPException(
        status_code=410,
        detail="Direct rep bootstrap is retired. Create an email invitation in the admin workspace.",
    )


@router.post("/upload-roster")
async def upload_roster(
    payload: RosterUploadRequest,
    auth_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        return await get_roster_service(db).upload_department_roster(
            user_id=auth_user["user_id"],
            department_code=payload.department_code,
            roster_data=[row.model_dump() for row in payload.roster],
        )
    except UserNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except AccessDeniedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/roster")
async def list_roster(
    department_code: str,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    auth_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        return await get_roster_service(db).list_department_roster(
            user_id=auth_user["user_id"],
            department_code=department_code,
            limit=limit,
            offset=offset,
        )
    except UserNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except AccessDeniedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.patch("/roster/{roster_id}")
async def update_roster_entry(
    roster_id: str,
    payload: RosterEntryUpdateRequest,
    department_code: str,
    auth_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        return await get_roster_service(db).update_roster_entry(
            user_id=auth_user["user_id"],
            roster_id=roster_id,
            department_code=department_code,
            matric_number=payload.matric_number,
            full_name=payload.full_name,
        )
    except UserNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except AccessDeniedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/lookup-matric", dependencies=[Depends(lookup_rate_limiter)])
async def lookup_matric(
    payload: LookupMatricRequest,
    db: AsyncSession = Depends(get_db),
):
    # Kept separate from login input below; this endpoint accepts matric + department.
    try:
        return await get_roster_service(db).lookup_matric_number(
            matric_number=payload.matric_number,
            department_code=payload.department_code,
            department_id=payload.department_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/claim", dependencies=[Depends(claim_rate_limiter)])
async def claim_account(
    payload: ClaimAccountRequest,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
):
    try:
        result = await get_student_claim_service(db).claim_student_account(
            matric_number=payload.matric_number,
            department_code=payload.department_code,
            department_id=payload.department_id,
            email=payload.email,
            password=payload.password,
            phone=payload.phone,
            dva_consent=payload.dva_consent,
        )
        background_tasks.add_task(process_dva_assignment, result["user_id"])
        return result
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except SupabaseAuthError as exc:
        raise HTTPException(status_code=502, detail="Could not provision Supabase account") from exc


@router.post(
    "/admin/reconcile-provisioning",
    dependencies=[Depends(_verify_bootstrap_secret)],
)
async def reconcile_provisioning(db: AsyncSession = Depends(get_db)):
    try:
        return await get_provisioning_reconciliation_service(db).reconcile_provisioning()
    except SupabaseAuthError as exc:
        raise HTTPException(
            status_code=502, detail="Could not inspect Supabase Auth users"
        ) from exc
    except Exception as exc:
        logger.exception("provisioning_reconciliation_failed")
        raise HTTPException(
            status_code=500, detail="Provisioning reconciliation failed"
        ) from exc


@router.post(
    "/admin/reconcile-dva/{user_id}",
    dependencies=[Depends(_verify_bootstrap_secret)],
    summary="Reconcile an existing Paystack DVA",
    description=(
        "Fetches an existing Paystack DVA by provider ID, verifies the customer's "
        "identity and environment, then links it to the specified CampusPay user. "
        "This does not create or assign a DVA. Requires X-Admin-Secret."
    ),
)
async def reconcile_dva(
    user_id: str,
    payload: DVAReconciliationRequest,
    db: AsyncSession = Depends(get_db),
):
    try:
        return await get_dva_reconciliation_service(db).reconcile(
            user_id=user_id,
            provider_dva_id=payload.provider_dva_id,
        )
    except DVAReconciliationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("dva_reconciliation_failed")
        raise HTTPException(
            status_code=500, detail="DVA reconciliation failed."
        ) from exc


@router.post("/login-matric", dependencies=[Depends(login_rate_limiter)])
async def login_matric(
    payload: LoginMatricRequest,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
):
    try:
        result = await get_auth_session_service(db).login_matric(
            matric_number=payload.matric_number,
            password=payload.password,
        )
        background_tasks.add_task(process_dva_assignment, result["user_id"])
        return result
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except SupabaseAuthError as exc:
        raise HTTPException(
            status_code=401,
            detail="Invalid matriculation number or password",
        ) from exc


@router.post("/login", dependencies=[Depends(login_rate_limiter)])
async def login(
    payload: LoginRequest,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
):
    try:
        result = await SupabaseSessionService().login(
            email=payload.email, password=payload.password
        )
        auth_user = result.get("user") or {}
        user_id = auth_user.get("id") if isinstance(auth_user, dict) else None
        if not isinstance(user_id, str) or not user_id:
            raise HTTPException(status_code=403, detail="This account is not registered in CampusPay.")
        profile = await db.get(users, user_id)
        if profile is None:
            raise HTTPException(status_code=403, detail="This account is not registered in CampusPay.")
        result.update({
            "user_id": profile.user_id,
            "role": profile.role.value,
            "full_name": profile.full_name,
            "matric_number": profile.matric_number,
        })
        if profile.role == approles.Student:
            background_tasks.add_task(process_dva_assignment, user_id)
        return result
    except SupabaseAuthError as exc:
        raise HTTPException(status_code=401, detail="Invalid email or password") from exc


@router.post("/refresh")
async def refresh(payload: RefreshSessionRequest):
    try:
        return await SupabaseSessionService().refresh(payload.refresh_token)
    except SupabaseAuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc


@router.post("/logout", status_code=204)
async def logout(credentials: HTTPAuthorizationCredentials = Depends(bearer)):
    try:
        await SupabaseSessionService().logout(credentials.credentials)
    except SupabaseAuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc


@router.post("/activity", status_code=204)
async def record_student_activity(
    auth_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Record foreground app activity at most once every 15 minutes per student."""
    now = datetime.now(timezone.utc)
    await db.execute(
        update(users)
        .where(
            users.user_id == auth_user["user_id"],
            users.role == approles.Student,
            or_(
                users.last_active_at.is_(None),
                users.last_active_at <= now - ACTIVITY_WRITE_INTERVAL,
            ),
        )
        .values(last_active_at=now)
    )
    await db.commit()
