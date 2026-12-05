import asyncio
import time
from types import SimpleNamespace

from starlette.requests import Request
from starlette.responses import Response

from app.core.database import record_query_timer, start_query_timer
from app.core.request_metrics import RequestMetrics, current_request_metrics
from app.main import log_request_timing


def test_request_metrics_accumulate_sql_timings():
    metrics = RequestMetrics(request_id="test-request")
    token = current_request_metrics.set(metrics)
    try:
        context = SimpleNamespace()
        start_query_timer(None, None, "SELECT 1", None, context, False)
        time.sleep(0.001)
        record_query_timer(None, None, "SELECT 1", None, context, False)
    finally:
        current_request_metrics.reset(token)

    assert metrics.db_query_count == 1
    assert metrics.db_query_total_ms > 0
    assert metrics.db_query_max_ms == metrics.db_query_total_ms
    assert metrics.db_query_max_fingerprint


def test_request_timing_middleware_returns_request_id_and_resets_context():
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/metrics-test",
        "raw_path": b"/metrics-test",
        "query_string": b"",
        "headers": [],
        "server": ("testserver", 80),
        "client": ("127.0.0.1", 12345),
    }
    request = Request(scope)

    async def call_next(_request):
        return Response(status_code=200)

    response = asyncio.run(log_request_timing(request, call_next))

    assert response.status_code == 200
    assert response.headers["X-Request-ID"]
    assert current_request_metrics.get() is None
