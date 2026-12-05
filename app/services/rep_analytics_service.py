"""Build rep-owned product roster and purchase analytics responses."""

from app.models.enums import approles
from app.repositories.rep_analytics import RepAnalyticsRepository
from app.repositories.user import UserRepository
from app.schemas.rep_analytics import (
    ProductAnalyticsFilter,
    ProductAnalyticsPagination,
    ProductAnalyticsSummary,
    ProductStudentStatus,
    RepProductAnalyticsResponse,
    RepProductListResponse,
    RepProductSummary,
)
from app.services.errors import (
    AccessDeniedError,
    ProductNotFoundError,
    UserDepartmentNotFoundError,
    UserNotFoundError,
)


class RepAnalyticsService:
    def __init__(
        self,
        analytics_repository: RepAnalyticsRepository,
        user_repository: UserRepository,
    ):
        self.analytics_repository = analytics_repository
        self.user_repository = user_repository

    async def list_products(
        self, rep_id: str, *, limit: int, offset: int
    ) -> RepProductListResponse:
        rep = await self._get_rep(rep_id)
        rows, total = await self.analytics_repository.list_product_summaries(
            rep_id=rep_id,
            department_id=rep.department_id,
            limit=limit,
            offset=offset,
        )
        products = []
        for product, total_students, paid_count, delivered_count in rows:
            products.append(
                RepProductSummary(
                    product_id=product.product_id,
                    name=product.name,
                    price_kobo=product.price_kobo,
                    is_available=product.is_available,
                    total_students=total_students,
                    paid_count=paid_count,
                    delivered_count=delivered_count,
                    remaining_count=max(0, total_students - paid_count),
                )
            )
        return RepProductListResponse(
            products=products, total=total, limit=limit, offset=offset
        )

    async def get_product_analytics(
        self,
        rep_id: str,
        product_id: str,
        *,
        status_filter: ProductAnalyticsFilter,
        limit: int,
        offset: int,
    ) -> RepProductAnalyticsResponse:
        rep, product = await self.analytics_repository.get_rep_and_owned_product(
            rep_id=rep_id, product_id=product_id
        )
        if rep is None:
            raise UserNotFoundError("Representative profile not found")
        self._validate_rep(rep)
        if product is None:
            raise ProductNotFoundError("Product not found")

        summary, total, rows = await self.analytics_repository.get_product_students(
            product_id=product_id,
            rep_id=rep_id,
            department_id=rep.department_id,
            status_filter=status_filter,
            limit=limit,
            offset=offset,
        )
        students = [
            ProductStudentStatus(
                full_name=row.full_name,
                matric_number=row.matric_number,
                roster_claimed=row.roster_claimed,
                payment_status="paid" if row.is_paid else "remaining",
                delivery_status=(
                    "delivered"
                    if row.is_delivered
                    else "awaiting_delivery"
                    if row.is_paid
                    else "not_purchased"
                ),
                paid_at=row.paid_at,
                delivered_at=row.delivered_at,
            )
            for row in rows
        ]
        total_students = summary.total_students
        paid_count = summary.paid_count
        delivered_count = summary.delivered_count
        return RepProductAnalyticsResponse(
            product_id=product.product_id,
            product_name=product.name,
            status_filter=status_filter,
            summary=ProductAnalyticsSummary(
                total_students=total_students,
                paid_count=paid_count,
                delivered_count=delivered_count,
                remaining_count=max(0, total_students - paid_count),
            ),
            students=students,
            pagination=ProductAnalyticsPagination(
                total=total, limit=limit, offset=offset
            ),
        )

    async def _get_rep(self, rep_id: str):
        rep = await self.user_repository.get_user_by_id(rep_id)
        if rep is None:
            raise UserNotFoundError("Representative profile not found")
        self._validate_rep(rep)
        return rep

    @staticmethod
    def _validate_rep(rep):
        if rep.role not in (approles.Rep, approles.Admin):
            raise AccessDeniedError("Representative access required")
        if not rep.department_id:
            raise UserDepartmentNotFoundError(
                "Representative department is not configured"
            )
