from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.models.enums import approles
from app.api.catalog import router as catalog_router
from app.services.catalog_service import CatalogService
from app.services.errors import AccessDeniedError, UserDepartmentNotFoundError


def make_service():
    session = AsyncMock()
    catalog_repository = MagicMock()
    user_repository = MagicMock()
    service = CatalogService(session, catalog_repository, user_repository)
    return service, catalog_repository, user_repository


def test_catalog_router_uses_department_catalog_route_instead_of_rep_detail_route():
    get_paths = {
        route.path
        for route in catalog_router.routes
        if "GET" in getattr(route, "methods", set())
    }

    assert "/api/catalog/products" in get_paths
    assert "/api/catalog/reps/{rep_id}" not in get_paths


@pytest.mark.asyncio
async def test_department_catalog_uses_authenticated_students_department():
    service, catalog_repository, user_repository = make_service()
    user_repository.get_user_by_id = AsyncMock(
        return_value=SimpleNamespace(
            user_id="student-1",
            role=approles.Student,
            department_id="department-ds",
        )
    )
    product = SimpleNamespace(
        product_id="product-1",
        name="Data Science Manual",
        description="First semester manual",
        price_kobo=350_000,
        image_url=None,
    )
    catalog_repository.list_department_products = AsyncMock(
        return_value=[
            (
                product,
                "rep-1",
                "Mock Rep",
                "North Gate",
                "https://example.test/rep.png",
            )
        ]
    )

    result = await service.list_department_products(
        user_id="student-1", offset=20, limit=10
    )

    user_repository.get_user_by_id.assert_awaited_once_with("student-1")
    catalog_repository.list_department_products.assert_awaited_once_with(
        department_id="department-ds", offset=20, limit=10
    )
    assert len(result) == 1
    assert result[0].product_id == "product-1"
    assert result[0].price_kobo == 350_000
    assert result[0].rep_id == "rep-1"
    assert result[0].rep_name == "Mock Rep"
    assert "rep_is_open" not in result[0].model_dump()


@pytest.mark.asyncio
async def test_department_catalog_rejects_non_student_users():
    service, catalog_repository, user_repository = make_service()
    user_repository.get_user_by_id = AsyncMock(
        return_value=SimpleNamespace(role=approles.Rep, department_id="department-ds")
    )
    catalog_repository.list_department_products = AsyncMock()

    with pytest.raises(AccessDeniedError, match="Student access required"):
        await service.list_department_products("rep-1")

    catalog_repository.list_department_products.assert_not_awaited()


@pytest.mark.asyncio
async def test_department_catalog_rejects_students_without_department():
    service, catalog_repository, user_repository = make_service()
    user_repository.get_user_by_id = AsyncMock(
        return_value=SimpleNamespace(role=approles.Student, department_id=None)
    )
    catalog_repository.list_department_products = AsyncMock()

    with pytest.raises(UserDepartmentNotFoundError):
        await service.list_department_products("student-1")

    catalog_repository.list_department_products.assert_not_awaited()
