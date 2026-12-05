import time
from types import SimpleNamespace

import jwt
import pytest
from fastapi import HTTPException, status
from fastapi.testclient import TestClient

from app.core.rate_limiter import SimpleRateLimiter, _client_ip
from app.core.security import verify_supabase_token
from app.main import app


def test_supabase_rejects_invalid_access_token(monkeypatch):
    monkeypatch.setattr("app.core.config.settings.SUPABASE_URL", "https://project.supabase.co")
    monkeypatch.setattr(
        "app.core.config.settings.SUPABASE_JWT_SECRET",
        "test-supabase-jwt-secret-with-safe-length",
    )

    with pytest.raises(HTTPException) as exc_info:
        verify_supabase_token("not-a-valid-jwt")

    assert exc_info.value.status_code == status.HTTP_401_UNAUTHORIZED


def test_supabase_rejects_wrong_signature(monkeypatch):
    monkeypatch.setattr("app.core.config.settings.SUPABASE_URL", "https://project.supabase.co")
    monkeypatch.setattr(
        "app.core.config.settings.SUPABASE_JWT_SECRET",
        "expected-supabase-jwt-secret-with-safe-length",
    )
    token = jwt.encode(
        {
            "sub": "student-id",
            "role": "authenticated",
            "aud": "authenticated",
            "iss": "https://project.supabase.co/auth/v1",
            "iat": int(time.time()),
            "exp": int(time.time()) + 300,
        },
        "different-supabase-jwt-secret-with-safe-length",
        algorithm="HS256",
    )

    with pytest.raises(HTTPException) as exc_info:
        verify_supabase_token(token)

    assert exc_info.value.status_code == status.HTTP_401_UNAUTHORIZED


def test_rate_limiter_exceeded():
    limiter = SimpleRateLimiter(requests_per_minute=2)

    class MockClient:
        host = "127.0.0.1"

    class MockRequest:
        client = MockClient()

    request = MockRequest()
    limiter(request)
    limiter(request)

    with pytest.raises(HTTPException) as exc_info:
        limiter(request)

    assert exc_info.value.status_code == status.HTTP_429_TOO_MANY_REQUESTS
    assert exc_info.value.headers["Retry-After"]


def test_rate_limiter_uses_forwarded_ip_only_for_trusted_proxy(monkeypatch):
    monkeypatch.setattr(
        "app.core.config.settings.TRUSTED_PROXY_CIDRS", "10.0.2.100/32"
    )
    limiter = SimpleRateLimiter(requests_per_minute=1)
    request = SimpleNamespace(
        client=SimpleNamespace(host="10.0.2.100"),
        headers={"x-forwarded-for": "198.51.100.24"},
    )

    assert _client_ip(request, limiter.trusted_proxy_networks) == "198.51.100.24"


def test_rate_limiter_ignores_forwarded_ip_from_untrusted_peer(monkeypatch):
    monkeypatch.setattr(
        "app.core.config.settings.TRUSTED_PROXY_CIDRS", "10.0.2.100/32"
    )
    limiter = SimpleRateLimiter(requests_per_minute=1)
    request = SimpleNamespace(
        client=SimpleNamespace(host="198.51.100.30"),
        headers={"x-forwarded-for": "198.51.100.24"},
    )

    assert _client_ip(request, limiter.trusted_proxy_networks) == "198.51.100.30"


def test_rate_limiter_bounds_tracked_clients():
    limiter = SimpleRateLimiter(requests_per_minute=2, max_tracked_clients=2)
    for ip in ("198.51.100.1", "198.51.100.2", "198.51.100.3"):
        limiter(SimpleNamespace(client=SimpleNamespace(host=ip), headers={}))

    assert len(limiter.history) == 2


def test_unauthenticated_protected_endpoints_return_401():
    client = TestClient(app)

    assert client.get("/api/wallet").status_code == status.HTTP_401_UNAUTHORIZED
    assert client.get("/api/profile").status_code == status.HTTP_401_UNAUTHORIZED
