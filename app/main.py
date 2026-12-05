import asyncio
import json
import logging
import re
import time
from contextvars import Token
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import FastAPI, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from starlette.responses import JSONResponse

from app.api import (
    admin,
    auth,
    catalog,
    dashboard,
    feature_flags,
    notifications,
    orders,
    payouts,
    profile,
    rep_analytics,
    support,
    wallet,
    webhooks,
)
from app.core.config import settings
from app.core.database import get_db, sessionLocal
from app.core.request_metrics import RequestMetrics, current_request_metrics
from app.core.telemetry import (
    flush_request_failures,
    flush_request_metrics,
    record_request,
    run_telemetry_worker,
)
from app.services.push_delivery_worker import PushDeliveryWorker
from app.services.payout_reconciliation_worker import PayoutReconciliationWorker

logger = logging.getLogger(__name__)
request_timing_logger = logging.getLogger("campuspay.request_timing")
request_timing_logger.setLevel(logging.INFO)
request_timing_logger.propagate = False
if not request_timing_logger.handlers:
    timing_handler = logging.StreamHandler()
    timing_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    request_timing_logger.addHandler(timing_handler)

_started_at: datetime = datetime.now(timezone.utc)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    worker_task = asyncio.create_task(run_telemetry_worker(), name="campuspay-api-telemetry")
    push_worker_task = None
    if settings.WEB_PUSH_VAPID_PUBLIC_KEY and settings.WEB_PUSH_VAPID_PRIVATE_KEY:
        push_worker_task = asyncio.create_task(
            PushDeliveryWorker(sessionLocal).run_forever(),
            name="campuspay-push-delivery-worker",
        )
    else:
        logger.info("browser_push_delivery_disabled: VAPID keys are not configured")
    payout_reconciliation_task = None
    if settings.PAYSTACK_SECRET_KEY:
        payout_reconciliation_task = asyncio.create_task(
            PayoutReconciliationWorker(sessionLocal).run_forever(),
            name="campuspay-payout-reconciliation-worker",
        )
    else:
        logger.info("payout_reconciliation_worker_disabled: Paystack key is not configured")
    try:
        yield
    finally:
        for task in (worker_task, push_worker_task, payout_reconciliation_task):
            if task is not None:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        await flush_request_metrics()
        await flush_request_failures()


app = FastAPI(
    title="CampusPay Course-Rep Pilot Infrastructure",
    version="2.0.0",
    lifespan=lifespan,
)


@app.exception_handler(HTTPException)
async def capture_http_exception(request: Request, exc: HTTPException):
    metrics = current_request_metrics.get()
    if metrics is not None and isinstance(exc.detail, str):
        metrics.failure_message = exc.detail
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail},
        headers=exc.headers,
    )


def _safe_failure_message(response, status_code: int, fallback_message: str | None = None) -> str:
    """Extract only a short human-readable API error, never payload/validation data."""
    generic = (
        "Unexpected server error. Use the request ID to locate the server logs."
        if status_code >= 500 else "The API rejected this request."
    )
    if status_code == 422:
        return generic
    candidate = fallback_message.strip() if isinstance(fallback_message, str) else None
    body = getattr(response, "body", None) if response is not None else None
    decoded = None
    if isinstance(body, (bytes, bytearray)) and body:
        try:
            decoded = json.loads(body)
        except (UnicodeDecodeError, json.JSONDecodeError, TypeError):
            pass
    if isinstance(decoded, dict):
        for key in ("detail", "message", "error", "reason"):
            value = decoded.get(key)
            if isinstance(value, str) and value.strip():
                candidate = value.strip()
                break
    if not candidate:
        return generic
    candidate = re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", "[email]", candidate)
    candidate = re.sub(r"\b\d{6,}\b", "[number]", candidate)
    candidate = re.sub(
        r"(?i)(secret|token|password|authorization|api[_ -]?key)\s*[:=]\s*[^\s,;]+",
        r"\1=[redacted]", candidate,
    )
    return candidate[:1000]


@app.middleware("http")
async def log_request_timing(request, call_next):
    started = time.perf_counter()
    status_code = 500
    response = None
    metrics = RequestMetrics(request_id=uuid4().hex[:12])
    metrics_token: Token = current_request_metrics.set(metrics)
    try:
        response = await call_next(request)
        status_code = response.status_code
        response.headers["X-Request-ID"] = metrics.request_id
        return response
    except Exception as exc:
        metrics.failure_message = f"Unexpected server error ({type(exc).__name__}). Use the request ID to locate server logs."
        raise
    finally:
        try:
            route = request.scope.get("route")
            route_template = getattr(route, "path", "unmatched")
            duration_ms = (time.perf_counter() - started) * 1000
            request_timing_logger.info(
                "api_request_timing request_id=%s method=%s route=%s status=%s "
                "duration_ms=%.1f auth_ms=%.1f db_checkout_ms=%.1f "
                "db_query_count=%s db_query_total_ms=%.1f db_query_max_ms=%.1f "
                "db_query_max_fingerprint=%s",
                metrics.request_id,
                request.method,
                route_template,
                status_code,
                duration_ms,
                metrics.auth_ms,
                metrics.db_checkout_ms,
                metrics.db_query_count,
                metrics.db_query_total_ms,
                metrics.db_query_max_ms,
                metrics.db_query_max_fingerprint,
            )
            try:
                await record_request(
                    method=request.method,
                    route=route_template,
                    status_code=status_code,
                    duration_ms=duration_ms,
                    request_id=metrics.request_id,
                    failure_message=_safe_failure_message(response, status_code, metrics.failure_message)
                    if status_code >= 400 else None,
                )
            except Exception:
                logger.exception("api_request_telemetry_record_failed")
        finally:
            current_request_metrics.reset(metrics_token)

origins = settings.cors_allowed_origins

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_origin_regex=r"https?://(localhost|127\.0\.0\.1)(:\d+)?",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Request-ID"],
)

app.include_router(auth.router)
app.include_router(admin.router)
app.include_router(admin.public_router)
app.include_router(webhooks.router, tags=["webhooks"])
app.include_router(wallet.router, prefix="/api", tags=["wallet"])
app.include_router(dashboard.router)
app.include_router(profile.router)
app.include_router(orders.router)
app.include_router(orders.rep_router)
app.include_router(catalog.router)
app.include_router(feature_flags.router)
app.include_router(notifications.router)
app.include_router(payouts.router)
app.include_router(payouts.admin_router)
app.include_router(rep_analytics.router)
app.include_router(support.router)
app.include_router(support.admin_router)


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass


@app.get("/health")
async def health(db=Depends(get_db)):
    db_status = "unknown"
    db_error = None
    try:
        await db.execute(text("SELECT 1"))
        db_status = "ok"
    except Exception as e:
        db_status = "error"
        db_error = str(e)
        logger.error("health_check_db_error: %s", e)

    uptime_seconds = int((datetime.now(timezone.utc) - _started_at).total_seconds())

    return {
        "status": "live" if db_status == "ok" else "degraded",
        "service": "CampusPay Backend",
        "version": "2.0.0",
        "environment": settings.APP_ENV,
        "uptime_seconds": uptime_seconds,
        "database": db_status,
        **({"database_error": "Database connection error"} if db_error else {}),
    }
