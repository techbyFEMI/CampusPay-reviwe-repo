"""Request-local timing values for diagnosing API latency."""

from contextvars import ContextVar
from dataclasses import dataclass
from time import perf_counter


@dataclass
class RequestMetrics:
    request_id: str
    failure_message: str | None = None
    auth_ms: float = 0.0
    db_checkout_ms: float = 0.0
    db_query_count: int = 0
    db_query_total_ms: float = 0.0
    db_query_max_ms: float = 0.0
    db_query_max_fingerprint: str | None = None

    def record_auth(self, duration_ms: float) -> None:
        self.auth_ms += duration_ms

    def record_db_checkout(self, duration_ms: float) -> None:
        self.db_checkout_ms += duration_ms

    def record_db_query(self, duration_ms: float, fingerprint: str) -> None:
        self.db_query_count += 1
        self.db_query_total_ms += duration_ms
        if duration_ms > self.db_query_max_ms:
            self.db_query_max_ms = duration_ms
            self.db_query_max_fingerprint = fingerprint


current_request_metrics: ContextVar[RequestMetrics | None] = ContextVar(
    "current_request_metrics", default=None
)
def elapsed_ms(started: float) -> float:
    return (perf_counter() - started) * 1000
