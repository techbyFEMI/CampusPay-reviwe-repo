"""Low-overhead request aggregation and unusual-traffic email alerts."""

import asyncio
import logging
import re
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.core.config import settings
from app.core.database import sessionLocal
from app.models.admin import AdminAlert, ApiRequestFailure, ApiRequestMetric
from app.models.enums import approles
from app.models.identity import users
from app.models.notifications import Notification
from app.services.email_service import EmailDeliveryError, send_admin_alert


logger = logging.getLogger(__name__)
_pending: dict[tuple[datetime, str, str, int], dict[str, float]] = {}
_pending_lock = asyncio.Lock()
_recent: deque[tuple[datetime, str, int]] = deque()
_recent_lock = asyncio.Lock()
_pending_failures: list[dict] = []
_failure_queue_lock = asyncio.Lock()
_alert_cooldowns: dict[str, datetime] = {}
_push_cooldowns: dict[str, datetime] = {}
_WINDOW = timedelta(minutes=5)


def _minute(value: datetime) -> datetime:
    return value.replace(second=0, microsecond=0)


async def record_request(
    *, method: str, route: str, status_code: int, duration_ms: float,
    request_id: str = "unknown", failure_message: str | None = None,
) -> None:
    now = datetime.now(timezone.utc)
    key = (_minute(now), method[:12], route[:240], status_code)
    async with _pending_lock:
        bucket = _pending.setdefault(
            key,
            {"request_count": 0, "error_count": 0, "total_duration_ms": 0.0, "max_duration_ms": 0.0},
        )
        bucket["request_count"] += 1
        bucket["error_count"] += int(status_code >= 500)
        bucket["total_duration_ms"] += duration_ms
        bucket["max_duration_ms"] = max(bucket["max_duration_ms"], duration_ms)

    async with _recent_lock:
        cutoff = now - _WINDOW
        while _recent and _recent[0][0] < cutoff:
            _recent.popleft()
        _recent.append((now, route, status_code))
        recent = tuple(_recent)

    if 400 <= status_code <= 599:
        matching = sum(
            1 for at, seen_route, seen_status in recent
            if seen_route == route and seen_status == status_code and at >= now - _WINDOW
        )
        # Every 5xx is actionable. A 4xx is commonly expected user input,
        # so notify only when the same route/status repeats in a short burst.
        should_push = status_code >= 500 or matching >= 10
        cooldown_key = f"{method}:{route}:{status_code}"
        last_push = _push_cooldowns.get(cooldown_key)
        should_push = should_push and not (last_push and now - last_push < _WINDOW)
        if should_push:
            _push_cooldowns[cooldown_key] = now
        failure_id = str(uuid4())
        body = (
            f"{method} {route} returned HTTP {status_code}. Open the request to review details."
            if status_code >= 500 else
            f"{matching} requests to {route} returned HTTP {status_code} in 5 minutes."
        )
        async with _failure_queue_lock:
            _pending_failures.append({
                "failure_id": failure_id,
                "request_id": request_id[:32],
                "method": method[:12],
                "route": route[:240],
                "status_code": status_code,
                "message": (failure_message or "Request failed.")[:1000],
                "duration_ms": duration_ms,
                "created_at": now,
                "notify_admins": should_push,
                "notification_title": "API server error" if status_code >= 500 else "Repeated API failures",
                "notification_body": body[:300],
            })

    if not settings.RESEND_API_KEY or not settings.ADMIN_ALERT_EMAIL:
        return

    auth_paths = {"/api/auth/login", "/api/auth/login-matric", "/api/auth/claim"}
    signals = {
        "server_error_spike": sum(code >= 500 for _, _, code in recent) >= 5,
        "rate_limit_spike": sum(code == 429 for _, _, code in recent) >= 20,
        "auth_failure_spike": sum(code == 401 and path in auth_paths for _, path, code in recent) >= 25,
    }
    for kind, triggered in signals.items():
        if not triggered:
            continue
        last_sent = _alert_cooldowns.get(kind)
        if last_sent and (now - last_sent) < _WINDOW:
            continue
        _alert_cooldowns[kind] = now
        window_start = int(now.timestamp() // 300 * 300)
        asyncio.create_task(
            _create_and_email_alert(
                kind=kind,
                window_start=window_start,
                count=sum(
                    (code >= 500 if kind == "server_error_spike" else
                     code == 429 if kind == "rate_limit_spike" else
                     code == 401 and path in auth_paths)
                    for _, path, code in recent
                ),
                route=route,
            )
        )


async def _create_and_email_alert(*, kind: str, window_start: int, count: int, route: str) -> None:
    summaries = {
        "server_error_spike": ("high", "API server errors spiked"),
        "rate_limit_spike": ("medium", "API rate limits were triggered repeatedly"),
        "auth_failure_spike": ("medium", "Repeated authentication failures detected"),
    }
    severity, summary = summaries[kind]
    alert_key = f"{kind}:{window_start}"
    details = {"observed_count": count, "window_minutes": 5, "sample_route": route}
    async with sessionLocal() as session:
        statement = (
            pg_insert(AdminAlert)
            .values(
                alert_key=alert_key,
                kind=kind,
                severity=severity,
                summary=summary,
                details=details,
            )
            .on_conflict_do_nothing(index_elements=["alert_key"])
            .returning(AdminAlert.alert_id)
        )
        result = await session.execute(statement)
        alert_id = result.scalar_one_or_none()
        await session.commit()
        if alert_id is None:
            return
        try:
            sent = await send_admin_alert(
                subject=f"CampusPay alert: {summary}",
                summary=summary,
                details=(
                    f"Signal: {kind}\nObserved: {count} events in 5 minutes\n"
                    f"Sample route: {route}\nUTC time: {datetime.now(timezone.utc).isoformat()}"
                ),
            )
            if sent:
                alert = await session.get(AdminAlert, alert_id)
                if alert:
                    alert.email_sent_at = datetime.now(timezone.utc)
                    await session.commit()
        except EmailDeliveryError:
            logger.exception("admin_alert_email_delivery_failed", extra={"alert_kind": kind})
        except Exception:
            logger.exception("admin_alert_recording_failed", extra={"alert_kind": kind})


async def flush_request_metrics() -> None:
    async with _pending_lock:
        batch = _pending.copy()
        _pending.clear()
    if not batch:
        return

    values = [
        {
            "bucket_start": bucket_start,
            "method": method,
            "route": route,
            "status_code": status,
            **metrics,
        }
        for (bucket_start, method, route, status), metrics in batch.items()
    ]
    statement = pg_insert(ApiRequestMetric).values(values)
    statement = statement.on_conflict_do_update(
        constraint="uq_api_request_metric_bucket",
        set_={
            "request_count": ApiRequestMetric.request_count + statement.excluded.request_count,
            "error_count": ApiRequestMetric.error_count + statement.excluded.error_count,
            "total_duration_ms": ApiRequestMetric.total_duration_ms + statement.excluded.total_duration_ms,
            "max_duration_ms": func.greatest(
                ApiRequestMetric.max_duration_ms, statement.excluded.max_duration_ms
            ),
        },
    )
    try:
        async with sessionLocal() as session:
            await session.execute(statement)
            await session.commit()
    except Exception:
        async with _pending_lock:
            for key, metrics in batch.items():
                current = _pending.setdefault(
                    key,
                    {"request_count": 0, "error_count": 0, "total_duration_ms": 0.0, "max_duration_ms": 0.0},
                )
                current["request_count"] += metrics["request_count"]
                current["error_count"] += metrics["error_count"]
                current["total_duration_ms"] += metrics["total_duration_ms"]
                current["max_duration_ms"] = max(current["max_duration_ms"], metrics["max_duration_ms"])
        logger.exception("api_request_metrics_flush_failed")


async def flush_request_failures() -> None:
    async with _failure_queue_lock:
        batch = _pending_failures.copy()
        _pending_failures.clear()
    if not batch:
        return

    try:
        async with sessionLocal() as session:
            for item in batch:
                session.add(ApiRequestFailure(
                    failure_id=item["failure_id"],
                    request_id=item["request_id"],
                    method=item["method"],
                    route=item["route"],
                    status_code=item["status_code"],
                    message=item["message"],
                    duration_ms=item["duration_ms"],
                    created_at=item["created_at"],
                ))
            notified = [item for item in batch if item["notify_admins"]]
            if notified:
                admins = (await session.scalars(
                    select(users.user_id).where(users.role == approles.Admin)
                )).all()
                for item in notified:
                    for admin_id in admins:
                        session.add(Notification(
                            recipient_user_id=admin_id,
                            event_key=f"api-failure:{item['failure_id']}",
                            event_type="api.request_failed",
                            title=item["notification_title"],
                            body=item["notification_body"],
                            data={"target_path": f"/admin?section=activity&failure={item['failure_id']}"},
                        ))
            await session.commit()
    except Exception:
        async with _failure_queue_lock:
            _pending_failures[0:0] = batch
        logger.exception("api_request_failures_flush_failed")


async def run_telemetry_worker() -> None:
    while True:
        await asyncio.sleep(15)
        await flush_request_metrics()
        await flush_request_failures()
