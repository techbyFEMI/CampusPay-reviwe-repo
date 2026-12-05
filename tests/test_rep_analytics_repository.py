from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql, sqlite

from app.repositories.rep_analytics import RepAnalyticsRepository
from app.schemas.rep_analytics import ProductAnalyticsFilter


@pytest.mark.asyncio
async def test_product_analytics_queries_compile_for_postgres_and_sqlite():
    session = SimpleNamespace(
        execute=AsyncMock(
            side_effect=[
                SimpleNamespace(
                    first=lambda: (
                        SimpleNamespace(user_id="rep-1"),
                        SimpleNamespace(product_id="product-1"),
                    )
                ),
                SimpleNamespace(all=lambda: []),
                SimpleNamespace(scalar_one=lambda: 0),
                SimpleNamespace(
                    all=lambda: [
                        SimpleNamespace(
                            roster_id=None,
                            full_name=None,
                            matric_number=None,
                            roster_claimed=None,
                            is_paid=None,
                            is_delivered=None,
                            paid_at=None,
                            delivered_at=None,
                            total_students=0,
                            paid_count=0,
                            delivered_count=0,
                            filtered_total=0,
                        )
                    ]
                ),
            ]
        )
    )
    repository = RepAnalyticsRepository(session)

    await repository.get_rep_and_owned_product(
        rep_id="rep-1", product_id="product-1"
    )
    await repository.list_product_summaries(
        rep_id="rep-1", department_id="dept-1", limit=50, offset=0
    )
    await repository.get_product_students(
        product_id="product-1",
        rep_id="rep-1",
        department_id="dept-1",
        status_filter=ProductAnalyticsFilter.remaining,
        limit=20,
        offset=0,
    )

    for call in session.execute.await_args_list:
        statement = call.args[0]
        str(statement.compile(dialect=postgresql.dialect()))
        str(statement.compile(dialect=sqlite.dialect()))
    assert session.execute.await_count == 4


def test_purchase_state_metrics_use_successful_orders_only():
    statement = RepAnalyticsRepository._order_stats(
        product_id="product-1", rep_id="rep-1"
    )

    sql = str(
        select(statement).compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    assert "approved" in sql
    assert "delivered" in sql
