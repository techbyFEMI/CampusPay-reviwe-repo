from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL, make_url


_LOCAL_DATABASE_HOSTS = {"localhost", "127.0.0.1", "::1"}


def normalize_async_database_url(database_url: str) -> URL:
    """Normalize provider PostgreSQL URLs for SQLAlchemy's asyncpg driver.

    Neon and other libpq clients may include ``sslmode`` and
    ``channel_binding`` query parameters. TLS is configured via asyncpg's
    ``ssl`` connect argument instead, and asyncpg does not implement libpq's
    channel-binding option.
    """
    url = make_url(database_url)
    if url.drivername in {"postgres", "postgresql"}:
        url = url.set(drivername="postgresql+asyncpg")

    query = dict(url.query)
    query.pop("sslmode", None)
    query.pop("channel_binding", None)
    return url.set(query=query)


def database_pool_options(database_url: URL) -> dict[str, int]:
    """Return conservative per-process pool limits for the database endpoint."""
    if "-pooler." in (database_url.host or ""):
        # The Neon pooler manages Postgres-side connections; this small local
        # pool reuses client connections from a long-running API worker.
        return {"pool_size": 5, "max_overflow": 5, "pool_timeout": 30}

    return {"pool_size": 10, "max_overflow": 20, "pool_timeout": 30}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    DATABASE_URL: str
    DATABASE_SSL_MODE: (
        Literal["disable", "prefer", "require", "verify-ca", "verify-full"] | None
    ) = None
    APP_ENV: str = "production"
    # Set only to the actual proxy addresses/CIDRs that connect to this app.
    # Forwarded client-IP headers from other peers are ignored.
    TRUSTED_PROXY_CIDRS: str = ""
    CORS_ALLOWED_ORIGINS: str = "https://app.campuspay.live,https://campuspay-web.vercel.app,https://campuspay-3f39.onrender.com,https://campuspay-eta.vercel.app,https://campuspay-staging.pxxl.click"
    SECRET_KEY: str
    QR_SECRET_KEY: str
    ADMIN_BOOTSTRAP_SECRET: str | None = None
    RESEND_API_KEY: str | None = None
    RESEND_FROM_EMAIL: str = "CampusPay <no-reply@campuspay.live>"
    SUPPORT_EMAIL: str = "campuspaysupport@gmail.com"
    ADMIN_ALERT_EMAIL: str | None = None
    PUBLIC_APP_URL: str = "https://app.campuspay.live"

    SUPABASE_URL: str | None = None
    SUPABASE_JWT_SECRET: str | None = None
    SUPABASE_ANON_KEY: str | None = None
    SUPABASE_SERVICE_ROLE_KEY: str | None = None
    PAYSTACK_SECRET_KEY: str | None = None
    PAYSTACK_PUBLIC_KEY: str | None = None
    PAYSTACK_WEBHOOK_SECRET: str | None = None
    PAYSTACK_WEBHOOK_SECRET_PREVIOUS: str | None = None
    PAYSTACK_DVA_PREFERRED_BANK: str | None = None
    WEB_PUSH_VAPID_PUBLIC_KEY: str | None = None
    WEB_PUSH_VAPID_PRIVATE_KEY: str | None = None
    WEB_PUSH_VAPID_SUBJECT: str = "mailto:support@campuspay.app"

    @property
    def async_database_url(self) -> URL:
        return normalize_async_database_url(self.DATABASE_URL)

    @property
    def database_ssl_mode(self) -> str | None:
        if self.DATABASE_SSL_MODE is not None:
            return None if self.DATABASE_SSL_MODE == "disable" else self.DATABASE_SSL_MODE

        original_url = make_url(self.DATABASE_URL)
        ssl_mode = original_url.query.get("sslmode")
        if ssl_mode is not None:
            return None if ssl_mode == "disable" else ssl_mode

        if original_url.host in _LOCAL_DATABASE_HOSTS:
            return None
        return "require"

    @property
    def database_connect_args(self) -> dict[str, str]:
        ssl_mode = self.database_ssl_mode
        return {"ssl": ssl_mode} if ssl_mode is not None else {}

    @property
    def cors_allowed_origins(self) -> list[str]:
        return [
            origin.strip()
            for origin in self.CORS_ALLOWED_ORIGINS.split(",")
            if origin.strip()
        ]

    @property
    def trusted_proxy_cidrs(self) -> list[str]:
        return [
            cidr.strip()
            for cidr in self.TRUSTED_PROXY_CIDRS.split(",")
            if cidr.strip()
        ]

settings = Settings()
