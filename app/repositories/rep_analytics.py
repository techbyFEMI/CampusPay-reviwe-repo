"""Roster-based analytics for a representative's products."""

from types import SimpleNamespace

from sqlalchemy import and_, case, distinct, func, select, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.models.catalog import products
from app.models.enums import deliverystat, paymentstat
from app.models.identity import rosters, users
from app.models.orders import orders
from app.schemas.rep_analytics import ProductAnalyticsFilter


class RepAnalyticsRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_rep_and_owned_product(self, *, rep_id: str, product_id: str):
        result = await self.session.execute(
            select(users, products)
            .outerjoin(
                products,
                and_(
                    products.rep_id == users.user_id,
                    products.product_id == product_id,
                ),
            )
            .where(users.user_id == rep_id)
        )
        row = result.first()
        return (row[0], row[1]) if row is not None else (None, None)

    async def list_product_summaries(
        self, rep_id: str, department_id: str, limit: int, offset: int
    ):
        student = aliased(users)
        order_stats = self._order_stats(rep_id=rep_id)
        statement = (
            select(
                products,
                func.count(distinct(rosters.roster_id)).label("total_students"),
                func.count(
                    distinct(
                        case(
                            (order_stats.c.is_paid == 1, rosters.roster_id),
                            else_=None,
                        )
                    )
                ).label("paid_count"),
                func.count(
                    distinct(
                        case(
                            (order_stats.c.is_delivered == 1, rosters.roster_id),
                            else_=None,
                        )
                    )
                ).label("delivered_count"),
            )
            .select_from(products)
            .outerjoin(rosters, rosters.department_id == department_id)
            .outerjoin(
                student,
                and_(
                    student.matric_number == rosters.matric_number,
                    student.department_id == department_id,
                ),
            )
            .outerjoin(
                order_stats,
                and_(
                    order_stats.c.product_id == products.product_id,
                    order_stats.c.student_id == student.user_id,
                ),
            )
            .where(products.rep_id == rep_id)
            .group_by(*products.__table__.columns)
            .order_by(products.created_at.desc(), products.product_id.asc())
            .offset(offset)
            .limit(limit)
        )
        result = await self.session.execute(statement)
        products_with_counts = result.all()

        count_result = await self.session.execute(
            select(func.count()).select_from(products).where(products.rep_id == rep_id)
        )
        return products_with_counts, count_result.scalar_one()

    async def get_product_students(
        self,
        *,
        product_id: str,
        rep_id: str,
        department_id: str,
        status_filter: ProductAnalyticsFilter,
        limit: int,
        offset: int,
    ):
        student = aliased(users)
        order_stats = self._order_stats(product_id=product_id, rep_id=rep_id)
        paid = func.coalesce(order_stats.c.is_paid, 0)
        delivered = func.coalesce(order_stats.c.is_delivered, 0)
        base = (
            select(
                rosters.roster_id.label("roster_id"),
                rosters.full_name.label("full_name"),
                rosters.matric_number.label("matric_number"),
                rosters.is_claimed.label("roster_claimed"),
                paid.label("is_paid"),
                delivered.label("is_delivered"),
                order_stats.c.paid_at.label("paid_at"),
                order_stats.c.delivered_at.label("delivered_at"),
            )
            .select_from(rosters)
            .outerjoin(
                student,
                and_(
                    student.matric_number == rosters.matric_number,
                    student.department_id == department_id,
                ),
            )
            .outerjoin(order_stats, order_stats.c.student_id == student.user_id)
            .where(rosters.department_id == department_id)
            .cte("student_status")
        )

        summary = select(
            func.count().label("total_students"),
            func.coalesce(func.sum(case((base.c.is_paid == 1, 1), else_=0)), 0).label(
                "paid_count"
            ),
            func.coalesce(
                func.sum(case((base.c.is_delivered == 1, 1), else_=0)), 0
            ).label("delivered_count"),
        ).select_from(base).cte("analytics_summary")

        filtered = select(base)
        if status_filter == ProductAnalyticsFilter.paid:
            filtered = filtered.where(base.c.is_paid == 1)
        elif status_filter == ProductAnalyticsFilter.delivered:
            filtered = filtered.where(base.c.is_delivered == 1)
        elif status_filter == ProductAnalyticsFilter.remaining:
            filtered = filtered.where(base.c.is_paid == 0)

        filtered = filtered.cte("filtered_students")
        page = (
            select(filtered)
            .order_by(filtered.c.matric_number, filtered.c.roster_id)
            .offset(offset)
            .limit(limit)
            .cte("student_page")
        )
        filtered_total = (
            select(func.count()).select_from(filtered).scalar_subquery()
        )
        statement = (
            select(
                page.c.roster_id,
                page.c.full_name,
                page.c.matric_number,
                page.c.roster_claimed,
                page.c.is_paid,
                page.c.is_delivered,
                page.c.paid_at,
                page.c.delivered_at,
                summary.c.total_students,
                summary.c.paid_count,
                summary.c.delivered_count,
                filtered_total.label("filtered_total"),
            )
            .select_from(summary.outerjoin(page, true()))
        )
        result = await self.session.execute(statement)
        result_rows = result.all()
        first = result_rows[0]
        summary_result = SimpleNamespace(
            total_students=first.total_students,
            paid_count=first.paid_count,
            delivered_count=first.delivered_count,
        )
        page_rows = [
            SimpleNamespace(
                roster_id=row.roster_id,
                full_name=row.full_name,
                matric_number=row.matric_number,
                roster_claimed=row.roster_claimed,
                is_paid=row.is_paid,
                is_delivered=row.is_delivered,
                paid_at=row.paid_at,
                delivered_at=row.delivered_at,
            )
            for row in result_rows
            if row.roster_id is not None
        ]
        return summary_result, first.filtered_total, page_rows

    @staticmethod
    def _order_stats(*, product_id: str | None = None, rep_id: str | None = None):
        is_approved = orders.payment_status == paymentstat.approved
        is_delivered = and_(
            is_approved, orders.delivery_status == deliverystat.delivered
        )
        statement = select(
            orders.product_id.label("product_id"),
            orders.student_id.label("student_id"),
            func.max(case((is_approved, 1), else_=0)).label("is_paid"),
            func.max(case((is_delivered, 1), else_=0)).label("is_delivered"),
            func.max(case((is_approved, orders.created_at), else_=None)).label(
                "paid_at"
            ),
            func.max(case((is_delivered, orders.delivered_at), else_=None)).label(
                "delivered_at"
            ),
        ).group_by(orders.product_id, orders.student_id)
        if product_id is not None:
            statement = statement.where(orders.product_id == product_id)
        if rep_id is not None:
            statement = statement.where(orders.rep_id == rep_id)
        return statement.subquery()
