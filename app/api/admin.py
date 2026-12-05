"""Admin-only operations, observability, alerts, and representative invitations."""

import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.core.security import get_current_user
from app.core.rate_limiter import rep_invitation_rate_limiter
from app.dependencies.auth import get_rep_bootstrap_service
from app.models.admin import AdminAlert, ApiRequestFailure, ApiRequestMetric, RepInvitation
from app.models.enums import approles, paymentstat
from app.models.identity import DepartmentSession, departments, users
from app.models.orders import orders
from app.models.payout import RepPayout
from app.providers.paystack.transfers import (
    PaystackTransferOutcomeUnknownError,
    PaystackTransferRejectedError,
    PaystackTransfersClient,
)
from app.schemas.admin import (
    DepartmentSessionAssign,
    DepartmentSessionCreate,
    RepInvitationComplete,
    RepInvitationCreate,
)
from app.services.email_service import EmailDeliveryError, send_rep_invitation
from app.services.supabase_auth import SupabaseAuthError


router = APIRouter(prefix="/api/admin", tags=["admin"])
public_router = APIRouter(prefix="/api/auth/rep-invitations", tags=["rep onboarding"])


async def require_admin(
    auth_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> users:
    user = await db.get(users, auth_user["user_id"])
    if user is None or user.role != approles.Admin:
        raise HTTPException(status_code=403, detail="Admin access required.")
    return user


@router.get("/paystack/balance")
async def get_paystack_balance(_admin: users = Depends(require_admin)):
    """Return the live available NGN balance from the configured Paystack account."""
    try:
        return await PaystackTransfersClient().get_balance(currency="NGN")
    except (PaystackTransferOutcomeUnknownError, PaystackTransferRejectedError) as exc:
        raise HTTPException(
            status_code=502,
            detail="Could not retrieve the Paystack balance. Check the live API credentials and try again.",
        ) from exc


@router.get("/department-sessions")
async def list_department_sessions(
    _admin: users = Depends(require_admin), db: AsyncSession = Depends(get_db)
):
    rows = (await db.execute(
        select(DepartmentSession).order_by(DepartmentSession.name)
    )).scalars().all()
    return [
        {"session_id": row.session_id, "name": row.name, "is_active": row.is_active}
        for row in rows
    ]


@router.post("/department-sessions", status_code=201)
async def create_department_session(
    payload: DepartmentSessionCreate,
    _admin: users = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    exists = await db.scalar(
        select(DepartmentSession.session_id).where(
            func.lower(DepartmentSession.name) == payload.name.lower()
        )
    )
    if exists:
        raise HTTPException(status_code=409, detail="That class/session already exists.")
    row = DepartmentSession(name=payload.name)
    db.add(row)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(status_code=409, detail="That class/session already exists.") from exc
    await db.refresh(row)
    return {"session_id": row.session_id, "name": row.name, "is_active": row.is_active}


@router.get("/departments")
async def list_admin_departments(
    _admin: users = Depends(require_admin), db: AsyncSession = Depends(get_db)
):
    rows = (await db.execute(select(departments).order_by(departments.name, departments.code))).scalars().all()
    sessions = {
        row.session_id: row.name
        for row in (await db.execute(select(DepartmentSession))).scalars().all()
    }
    return [
        {
            "department_id": row.department_id,
            "name": row.name,
            "code": row.code,
            "session_id": row.session_id,
            "session_name": sessions.get(row.session_id),
        }
        for row in rows
    ]


@router.get("/students")
async def list_admin_students(
    q: str = "",
    limit: int = 50,
    offset: int = 0,
    _admin: users = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Paginated student directory and recent activity summary for admins."""
    now = datetime.now(timezone.utc)
    active_since = now - timedelta(days=30)
    limit = min(max(limit, 1), 100)
    offset = min(max(offset, 0), 100_000)
    search = q.strip()[:100]
    filters = [users.role == approles.Student]
    if search:
        pattern = f"%{search}%"
        filters.append(or_(
            users.full_name.ilike(pattern),
            users.email.ilike(pattern),
            users.matric_number.ilike(pattern),
        ))

    total = await db.scalar(
        select(func.count()).select_from(users).where(users.role == approles.Student)
    ) or 0
    active_30d = await db.scalar(
        select(func.count()).select_from(users).where(
            users.role == approles.Student,
            users.last_active_at >= active_since,
        )
    ) or 0
    matching = await db.scalar(
        select(func.count()).select_from(users).where(*filters)
    ) or 0

    statement = (
        select(users, departments.name, DepartmentSession.name)
        .outerjoin(departments, users.department_id == departments.department_id)
        .outerjoin(DepartmentSession, departments.session_id == DepartmentSession.session_id)
        .where(*filters)
        .order_by(users.last_active_at.desc().nullslast(), users.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    rows = (await db.execute(statement)).all()
    return {
        "total_students": int(total),
        "active_last_30_days": int(active_30d),
        "matching_students": int(matching),
        "limit": limit,
        "offset": offset,
        "items": [{
            "full_name": student.full_name,
            "email": student.email,
            "matric_number": student.matric_number,
            "department_name": department_name,
            "session_name": session_name,
            "created_at": student.created_at,
            "last_active_at": student.last_active_at,
        } for student, department_name, session_name in rows],
    }


@router.get("/student-activity")
async def get_admin_student_activity(
    active_days: int = 30,
    _admin: users = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Return only registered and recently active student counts for admins."""
    active_days = min(max(active_days, 1), 365)
    active_since = datetime.now(timezone.utc) - timedelta(days=active_days)
    total = await db.scalar(
        select(func.count()).select_from(users).where(users.role == approles.Student)
    ) or 0
    active_count = await db.scalar(
        select(func.count()).select_from(users).where(
            users.role == approles.Student,
            users.last_active_at >= active_since,
        )
    ) or 0
    return {
        "total_students": int(total),
        "active_students": int(active_count),
        "active_days": active_days,
    }


@router.patch("/departments/{department_id}/session")
async def assign_department_session(
    department_id: str,
    payload: DepartmentSessionAssign,
    _admin: users = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    department = await db.get(departments, department_id)
    session = await db.get(DepartmentSession, payload.session_id)
    if department is None or session is None or not session.is_active:
        raise HTTPException(status_code=404, detail="Department or active class/session not found.")
    department.session_id = session.session_id
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail="A department with this code already exists in that class/session.",
        ) from exc
    return {"ok": True, "department_id": department.department_id, "session_id": session.session_id}


@public_router.get("/sessions")
async def list_public_department_sessions(db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(
        select(DepartmentSession)
        .where(DepartmentSession.is_active.is_(True))
        .order_by(DepartmentSession.name)
    )).scalars().all()
    return [{"session_id": row.session_id, "name": row.name} for row in rows]


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


async def _deliver_invitation(invitation: RepInvitation, db: AsyncSession) -> None:
    if not settings.RESEND_API_KEY:
        raise HTTPException(status_code=503, detail="Rep invitation email is not configured yet.")
    raw_token = secrets.token_urlsafe(40)
    invitation.token_hash = _token_hash(raw_token)
    invitation.expires_at = datetime.now(timezone.utc) + timedelta(hours=48)
    await db.commit()
    link = f"{settings.PUBLIC_APP_URL.rstrip('/')}/rep-onboarding#token={raw_token}"
    try:
        await send_rep_invitation(email=invitation.email, link=link)
    except EmailDeliveryError as exc:
        raise HTTPException(status_code=502, detail="Invitation saved, but email delivery failed. Use Resend to retry.") from exc
    invitation.last_sent_at = datetime.now(timezone.utc)
    await db.commit()


@router.get("/overview")
async def admin_overview(
    _admin: users = Depends(require_admin), db: AsyncSession = Depends(get_db)
):
    now = datetime.now(timezone.utc)
    day_ago = now - timedelta(hours=24)
    metric_rows = (await db.execute(
        select(
            ApiRequestMetric.bucket_start,
            func.sum(ApiRequestMetric.request_count).label("requests"),
            func.sum(ApiRequestMetric.error_count).label("errors"),
            func.sum(ApiRequestMetric.total_duration_ms).label("duration_total"),
            func.max(ApiRequestMetric.max_duration_ms).label("duration_max"),
        ).where(ApiRequestMetric.bucket_start >= day_ago)
        .group_by(ApiRequestMetric.bucket_start)
        .order_by(ApiRequestMetric.bucket_start)
    )).all()
    route_rows = (await db.execute(
        select(
            ApiRequestMetric.method,
            ApiRequestMetric.route,
            func.sum(ApiRequestMetric.request_count).label("requests"),
            func.sum(ApiRequestMetric.error_count).label("errors"),
            func.sum(ApiRequestMetric.total_duration_ms).label("duration_total"),
            func.max(ApiRequestMetric.max_duration_ms).label("duration_max"),
        ).where(ApiRequestMetric.bucket_start >= day_ago)
        .group_by(ApiRequestMetric.method, ApiRequestMetric.route)
        .order_by(func.sum(ApiRequestMetric.request_count).desc())
        .limit(12)
    )).all()
    requests = sum(int(row.requests or 0) for row in metric_rows)
    errors = sum(int(row.errors or 0) for row in metric_rows)
    latency_total = sum(float(row.duration_total or 0) for row in metric_rows)
    latency_max = max((float(row.duration_max or 0) for row in metric_rows), default=0)
    roles = (await db.execute(select(users.role, func.count()).group_by(users.role))).all()
    order_count = await db.scalar(select(func.count()).select_from(orders)) or 0
    paid_count = await db.scalar(
        select(func.count()).select_from(orders).where(orders.payment_status == paymentstat.approved)
    ) or 0
    open_alerts = await db.scalar(
        select(func.count()).select_from(AdminAlert).where(AdminAlert.acknowledged_at.is_(None))
    ) or 0
    return {
        "generated_at": now,
        "requests_24h": requests,
        "errors_24h": errors,
        "error_rate_percent": round(errors * 100 / requests, 2) if requests else 0,
        "average_latency_ms": round(latency_total / requests, 1) if requests else 0,
        "max_latency_ms": round(latency_max, 1),
        "requests_by_minute": [
            {"at": row.bucket_start, "requests": int(row.requests or 0), "errors": int(row.errors or 0)}
            for row in metric_rows
        ],
        "top_routes": [
            {
                "method": row.method,
                "route": row.route,
                "requests": int(row.requests or 0),
                "errors": int(row.errors or 0),
                "average_latency_ms": round(float(row.duration_total or 0) / int(row.requests or 1), 1),
                "max_latency_ms": round(float(row.duration_max or 0), 1),
            }
            for row in route_rows
        ],
        "users_by_role": {str(role.value if hasattr(role, "value") else role): int(count) for role, count in roles},
        "orders_total": int(order_count),
        "orders_paid": int(paid_count),
        "open_alerts": int(open_alerts),
    }


@router.get("/charges")
async def list_admin_charges(
    _admin: users = Depends(require_admin), db: AsyncSession = Depends(get_db),
    days: int = 30, limit: int = 100,
):
    """Show real charges and their allocation for successful payments only."""
    days = min(max(days, 1), 365)
    limit = min(max(limit, 1), 200)
    since = datetime.now(timezone.utc) - timedelta(days=days)
    base_filter = (
        orders.payment_status == paymentstat.approved,
        orders.created_at >= since,
    )
    totals = (await db.execute(select(
        func.count(orders.order_id).label("count"),
        func.coalesce(func.sum(orders.item_price_kobo), 0).label("gross_kobo"),
        func.coalesce(func.sum(orders.fee_kobo), 0).label("fees_kobo"),
        func.coalesce(func.sum(orders.rep_share_kobo), 0).label("rep_share_kobo"),
        func.coalesce(func.sum(orders.campuspay_share_kobo), 0).label("campuspay_share_kobo"),
        func.coalesce(func.sum(orders.cashback_kobo), 0).label("cashback_kobo"),
        func.coalesce(func.sum(orders.provider_cost_kobo), 0).label("provider_cost_kobo"),
    ).where(*base_filter))).one()
    rows = (await db.scalars(
        select(orders).where(*base_filter).order_by(orders.created_at.desc()).limit(limit)
    )).all()
    return {
        "days": days,
        "generated_at": datetime.now(timezone.utc),
        "totals": {key: int(getattr(totals, key) or 0) for key in (
            "count", "gross_kobo", "fees_kobo", "rep_share_kobo",
            "campuspay_share_kobo", "cashback_kobo", "provider_cost_kobo",
        )},
        "items": [{
            "order_id": row.order_id,
            "description": row.item_description,
            "created_at": row.created_at,
            "gross_kobo": row.item_price_kobo,
            "fee_kobo": row.fee_kobo,
            "rep_share_kobo": row.rep_share_kobo,
            "campuspay_share_kobo": row.campuspay_share_kobo,
            "cashback_kobo": row.cashback_kobo,
            "provider_cost_kobo": row.provider_cost_kobo,
        } for row in rows],
    }


@router.get("/alerts")
async def list_alerts(
    _admin: users = Depends(require_admin), db: AsyncSession = Depends(get_db),
    limit: int = 50,
):
    limit = min(max(limit, 1), 100)
    rows = (await db.scalars(
        select(AdminAlert).order_by(AdminAlert.created_at.desc()).limit(limit)
    )).all()
    return [{
        "alert_id": row.alert_id, "kind": row.kind, "severity": row.severity,
        "summary": row.summary, "details": row.details, "created_at": row.created_at,
        "acknowledged_at": row.acknowledged_at, "email_sent_at": row.email_sent_at,
    } for row in rows]


@router.get("/failures")
async def list_failed_requests(
    _admin: users = Depends(require_admin), db: AsyncSession = Depends(get_db),
    hours: int = 24, limit: int = 50,
):
    """Return sanitized failed request events and a compact aggregate summary."""
    hours = min(max(hours, 1), 168)
    limit = min(max(limit, 1), 100)
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    rows = (await db.scalars(
        select(ApiRequestFailure)
        .where(ApiRequestFailure.created_at >= since)
        .order_by(ApiRequestFailure.created_at.desc())
        .limit(limit)
    )).all()
    count_4xx = await db.scalar(
        select(func.count()).select_from(ApiRequestFailure).where(
            ApiRequestFailure.created_at >= since,
            ApiRequestFailure.status_code.between(400, 499),
        )
    ) or 0
    count_5xx = await db.scalar(
        select(func.count()).select_from(ApiRequestFailure).where(
            ApiRequestFailure.created_at >= since,
            ApiRequestFailure.status_code.between(500, 599),
        )
    ) or 0
    return {
        "analytics": {
            "total": int(count_4xx + count_5xx),
            "client_errors": int(count_4xx),
            "server_errors": int(count_5xx),
            "hours": hours,
        },
        "items": [{
            "failure_id": row.failure_id,
            "request_id": row.request_id,
            "method": row.method,
            "route": row.route,
            "status_code": int(row.status_code),
            "message": row.message,
            "duration_ms": round(float(row.duration_ms or 0), 1),
            "created_at": row.created_at,
        } for row in rows],
    }


@router.get("/failures/{failure_id}")
async def get_failed_request(
    failure_id: str,
    _admin: users = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
    hours: int = 24,
):
    row = await db.get(ApiRequestFailure, failure_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Failed request not found.")
    hours = min(max(hours, 1), 168)
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    route_total = await db.scalar(
        select(func.count()).select_from(ApiRequestFailure).where(
            ApiRequestFailure.created_at >= since,
            ApiRequestFailure.route == row.route,
        )
    ) or 0
    same_status = await db.scalar(
        select(func.count()).select_from(ApiRequestFailure).where(
            ApiRequestFailure.created_at >= since,
            ApiRequestFailure.route == row.route,
            ApiRequestFailure.status_code == row.status_code,
        )
    ) or 0
    return {
        "failure_id": row.failure_id,
        "request_id": row.request_id,
        "method": row.method,
        "route": row.route,
        "status_code": int(row.status_code),
        "message": row.message,
        "duration_ms": round(float(row.duration_ms or 0), 1),
        "created_at": row.created_at,
        "analytics": {
            "route_failures": int(route_total),
            "same_status": int(same_status),
            "hours": hours,
        },
    }


@router.post("/alerts/{alert_id}/acknowledge")
async def acknowledge_alert(
    alert_id: str, admin: users = Depends(require_admin), db: AsyncSession = Depends(get_db)
):
    alert = await db.get(AdminAlert, alert_id)
    if alert is None:
        raise HTTPException(status_code=404, detail="Alert not found.")
    if alert.acknowledged_at is None:
        alert.acknowledged_at = datetime.now(timezone.utc)
        alert.acknowledged_by = admin.user_id
        await db.commit()
    return {"ok": True, "acknowledged_at": alert.acknowledged_at}


@router.get("/rep-invitations")
async def list_rep_invitations(
    _admin: users = Depends(require_admin), db: AsyncSession = Depends(get_db)
):
    rows = (await db.scalars(
        select(RepInvitation).order_by(RepInvitation.created_at.desc()).limit(100)
    )).all()
    return [{
        "invitation_id": row.invitation_id, "email": row.email,
        "created_at": row.created_at, "expires_at": row.expires_at,
        "accepted_at": row.accepted_at, "revoked_at": row.revoked_at,
        "last_sent_at": row.last_sent_at,
    } for row in rows]


@router.post("/rep-invitations", status_code=201)
async def create_rep_invitation(
    payload: RepInvitationCreate, admin: users = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    existing_user = await db.scalar(select(users.user_id).where(func.lower(users.email) == payload.email))
    if existing_user:
        raise HTTPException(status_code=409, detail="An account already exists for this email.")
    invitation = await db.scalar(select(RepInvitation).where(
        RepInvitation.email == payload.email,
        RepInvitation.accepted_at.is_(None),
        RepInvitation.revoked_at.is_(None),
    ))
    if invitation is None:
        invitation = RepInvitation(
            email=payload.email,
            invited_by=admin.user_id,
            token_hash=_token_hash(secrets.token_urlsafe(40)),
            created_at=datetime.now(timezone.utc),
            expires_at=datetime.now(timezone.utc) + timedelta(hours=48),
        )
        db.add(invitation)
        await db.flush()
    await _deliver_invitation(invitation, db)
    return {"invitation_id": invitation.invitation_id, "email": invitation.email,
            "expires_at": invitation.expires_at, "last_sent_at": invitation.last_sent_at}


@router.post("/rep-invitations/{invitation_id}/resend")
async def resend_rep_invitation(
    invitation_id: str, _admin: users = Depends(require_admin), db: AsyncSession = Depends(get_db)
):
    invitation = await db.get(RepInvitation, invitation_id)
    if invitation is None or invitation.accepted_at or invitation.revoked_at:
        raise HTTPException(status_code=404, detail="Active invitation not found.")
    await _deliver_invitation(invitation, db)
    return {"ok": True, "expires_at": invitation.expires_at, "last_sent_at": invitation.last_sent_at}


@router.post("/rep-invitations/{invitation_id}/revoke")
async def revoke_rep_invitation(
    invitation_id: str, _admin: users = Depends(require_admin), db: AsyncSession = Depends(get_db)
):
    invitation = await db.get(RepInvitation, invitation_id)
    if invitation is None:
        raise HTTPException(status_code=404, detail="Invitation not found.")
    if invitation.accepted_at is not None:
        raise HTTPException(status_code=409, detail="An accepted invitation cannot be revoked.")
    invitation.revoked_at = datetime.now(timezone.utc)
    invitation.token_hash = _token_hash(secrets.token_urlsafe(40))
    await db.commit()
    return {"ok": True}


@public_router.get("/inspect", dependencies=[Depends(rep_invitation_rate_limiter)])
async def inspect_rep_invitation(token: str, db: AsyncSession = Depends(get_db)):
    invitation = await db.scalar(select(RepInvitation).where(RepInvitation.token_hash == _token_hash(token)))
    now = datetime.now(timezone.utc)
    if invitation is None or invitation.accepted_at or invitation.revoked_at or invitation.expires_at <= now:
        raise HTTPException(status_code=410, detail="This invitation is invalid or has expired.")
    return {"email": invitation.email, "expires_at": invitation.expires_at}


@public_router.post("/complete", dependencies=[Depends(rep_invitation_rate_limiter)])
async def complete_rep_invitation(
    payload: RepInvitationComplete, db: AsyncSession = Depends(get_db),
):
    now = datetime.now(timezone.utc)
    invitation_id = await db.scalar(
        update(RepInvitation)
        .where(
            RepInvitation.token_hash == _token_hash(payload.token),
            RepInvitation.accepted_at.is_(None),
            RepInvitation.redeeming_at.is_(None),
            RepInvitation.revoked_at.is_(None),
            RepInvitation.expires_at > now,
        )
        .values(redeeming_at=now)
        .returning(RepInvitation.invitation_id)
    )
    if invitation_id is None:
        raise HTTPException(status_code=410, detail="This invitation is invalid or has expired.")
    await db.commit()
    invitation = await db.get(RepInvitation, invitation_id)
    try:
        service = get_rep_bootstrap_service(db)
        result = await service.bootstrap_rep(
            matric_number=payload.matric_number, full_name=payload.full_name,
            email=invitation.email, password=payload.password, phone=payload.phone,
            transaction_pin=payload.transaction_pin,
            department_name=payload.department_name, department_code=payload.department_code,
            session_id=payload.session_id,
        )
    except ValueError as exc:
        await db.rollback()
        invitation = await db.get(RepInvitation, invitation_id)
        invitation.redeeming_at = None
        await db.commit()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except SupabaseAuthError as exc:
        await db.rollback()
        invitation = await db.get(RepInvitation, invitation_id)
        invitation.redeeming_at = None
        await db.commit()
        raise HTTPException(status_code=502, detail="Could not provision the representative account.") from exc
    except Exception:
        await db.rollback()
        invitation = await db.get(RepInvitation, invitation_id)
        if invitation is not None:
            invitation.redeeming_at = None
            await db.commit()
        raise
    invitation.accepted_at = datetime.now(timezone.utc)
    invitation.redeeming_at = None
    await db.commit()
    return result
