from app.core.config import (
    Settings,
    database_pool_options,
    normalize_async_database_url,
)


def make_settings(database_url: str, **overrides) -> Settings:
    values = {
        "DATABASE_URL": database_url,
        "DATABASE_SSL_MODE": None,
        "SECRET_KEY": "test-secret",
        "QR_SECRET_KEY": "test-qr-secret",
    }
    values.update(overrides)
    return Settings(**values)


def test_normalizes_neon_libpq_url_for_asyncpg_without_leaking_credentials():
    raw_url = (
        "postgresql://test_user:test_password@ep-staging-pooler.example.neon.tech/neondb"
        "?sslmode=require&channel_binding=require"
    )

    normalized = normalize_async_database_url(raw_url)

    assert normalized.drivername == "postgresql+asyncpg"
    assert normalized.host == "ep-staging-pooler.example.neon.tech"
    assert normalized.username == "test_user"
    assert normalized.password == "test_password"
    assert "sslmode" not in normalized.query
    assert "channel_binding" not in normalized.query


def test_neon_pooled_endpoint_uses_small_bounded_application_pool():
    database_url = normalize_async_database_url(
        "postgresql://user:pass@ep-staging-pooler.example.neon.tech/neondb"
    )

    assert database_pool_options(database_url) == {
        "pool_size": 5,
        "max_overflow": 5,
        "pool_timeout": 30,
    }


def test_direct_endpoint_keeps_existing_pool_limits():
    database_url = normalize_async_database_url(
        "postgresql://user:pass@ep-staging.example.neon.tech/neondb"
    )

    assert database_pool_options(database_url) == {
        "pool_size": 10,
        "max_overflow": 20,
        "pool_timeout": 30,
    }


def test_remote_database_url_requires_tls_by_default():
    settings = make_settings("postgresql+asyncpg://user:pass@db.example.com/campuspay")

    assert settings.database_ssl_mode == "require"
    assert settings.database_connect_args == {"ssl": "require"}


def test_local_database_url_does_not_require_tls_by_default():
    settings = make_settings("postgresql+asyncpg://campuspay:local@localhost:5432/campuspay")

    assert settings.database_ssl_mode is None
    assert settings.database_connect_args == {}


def test_explicit_database_ssl_mode_overrides_url_inference():
    settings = make_settings(
        "postgresql+asyncpg://campuspay:local@localhost:5432/campuspay",
        DATABASE_SSL_MODE="require",
    )

    assert settings.database_connect_args == {"ssl": "require"}
