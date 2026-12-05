from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.models.enums import approles
from app.schemas.rep_analytics import ProductAnalyticsFilter
from app.services.errors import AccessDeniedError, ProductNotFoundError
from app.services.rep_analytics_service import RepAnalyticsService


def make_service(*, role=approles.Rep, product=None):
    analytics_repository = MagicMock()
    analytics_repository.list_product_summaries = AsyncMock(
        return_value=([], 0)
    )
    rep = SimpleNamespace(user_id="rep-1", role=role, department_id="dept-1")
    analytics_repository.get_rep_and_owned_product = AsyncMock(
        return_value=(rep, product)
    )
    analytics_repository.get_product_students = AsyncMock()
    user_repository = MagicMock()
    user_repository.get_user_by_id = AsyncMock(
        return_value=rep
    )
    return (
        RepAnalyticsService(analytics_repository, user_repository),
        analytics_repository,
    )


@pytest.mark.asyncio
async def test_rep_product_list_shows_aggregate_counts_only():
    product = SimpleNamespace(
        product_id="product-1",
        name="CSC manual",
        price_kobo=350_000,
        is_available=True,
    )
    service, repository = make_service()
    repository.list_product_summaries.return_value = ([(product, 100, 40, 12)], 1)

    result = await service.list_products("rep-1", limit=50, offset=0)

    assert result.total == 1
    assert result.products[0].total_students == 100
    assert result.products[0].paid_count == 40
    assert result.products[0].delivered_count == 12
    assert result.products[0].remaining_count == 60
    assert not hasattr(result.products[0], "students")
    repository.list_product_summaries.assert_awaited_once_with(
        rep_id="rep-1", department_id="dept-1", limit=50, offset=0
    )


@pytest.mark.asyncio
async def test_product_analytics_uses_roster_for_remaining_students():
    product = SimpleNamespace(product_id="product-1", name="CSC manual")
    service, repository = make_service(product=product)
    repository.get_product_students.return_value = (
        SimpleNamespace(total_students=4, paid_count=2, delivered_count=1),
        1,
        [
            SimpleNamespace(
                full_name="Student Two",
                matric_number="CSC/25/002",
                roster_claimed=True,
                is_paid=0,
                is_delivered=0,
                paid_at=None,
                delivered_at=None,
            )
        ],
    )

    result = await service.get_product_analytics(
        "rep-1",
        "product-1",
        status_filter=ProductAnalyticsFilter.remaining,
        limit=20,
        offset=0,
    )

    assert result.summary.total_students == 4
    assert result.summary.paid_count == 2
    assert result.summary.delivered_count == 1
    assert result.summary.remaining_count == 2
    assert result.status_filter == ProductAnalyticsFilter.remaining
    assert result.students[0].payment_status == "remaining"
    assert result.students[0].delivery_status == "not_purchased"
    repository.get_product_students.assert_awaited_once_with(
        product_id="product-1",
        rep_id="rep-1",
        department_id="dept-1",
        status_filter=ProductAnalyticsFilter.remaining,
        limit=20,
        offset=0,
    )
    repository.get_rep_and_owned_product.assert_awaited_once_with(
        rep_id="rep-1", product_id="product-1"
    )


@pytest.mark.asyncio
async def test_analytics_rejects_another_users_product_without_querying_roster():
    service, repository = make_service(product=None)

    with pytest.raises(ProductNotFoundError):
        await service.get_product_analytics(
            "rep-1",
            "someone-elses-product",
            status_filter=ProductAnalyticsFilter.all,
            limit=20,
            offset=0,
        )

    repository.get_product_students.assert_not_awaited()


@pytest.mark.asyncio
async def test_student_cannot_read_rep_analytics():
    service, repository = make_service(role=approles.Student)

    with pytest.raises(AccessDeniedError):
        await service.list_products("student-1", limit=50, offset=0)

    repository.list_product_summaries.assert_not_awaited()
