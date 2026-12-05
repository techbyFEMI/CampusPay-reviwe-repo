import hashlib
from time import perf_counter

from app.core.config import database_pool_options, settings
from sqlalchemy import event
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker

from app.core.request_metrics import current_request_metrics, elapsed_ms

DATABASE_URL = settings.async_database_url

engine_options = {
    "pool_pre_ping": True,
    "pool_recycle": 1800,
    "connect_args": settings.database_connect_args,
}

# A bounded process-local pool reuses client connections to Neon PgBouncer.
# Limits are per worker process; see database_pool_options for sizing.
engine_options.update(database_pool_options(DATABASE_URL))

engine = create_async_engine(
    DATABASE_URL,
    **engine_options,
)


@event.listens_for(engine.sync_engine, "before_cursor_execute")
def start_query_timer(_conn, _cursor, _statement, _parameters, context, _many):
    if current_request_metrics.get() is not None:
        context._campuspay_query_started = perf_counter()
        normalized = " ".join(_statement.split())
        context._campuspay_query_fingerprint = hashlib.sha256(
            normalized.encode("utf-8")
        ).hexdigest()[:12]


@event.listens_for(engine.sync_engine, "after_cursor_execute")
def record_query_timer(_conn, _cursor, _statement, _parameters, context, _many):
    started = getattr(context, "_campuspay_query_started", None)
    metrics = current_request_metrics.get()
    if started is not None and metrics is not None:
        metrics.record_db_query(
            elapsed_ms(started),
            getattr(context, "_campuspay_query_fingerprint", "unknown"),
        )


sessionLocal = async_sessionmaker(
    engine, autoflush=False, expire_on_commit=False, class_=AsyncSession
)


class Base(DeclarativeBase):
    pass


async def get_db():
    async with sessionLocal() as session:
        try:
            metrics = current_request_metrics.get()
            if metrics is not None:
                started = perf_counter()
                try:
                    await session.connection()
                finally:
                    metrics.record_db_checkout(elapsed_ms(started))
            yield session
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()
