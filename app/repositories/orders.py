from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.models.enums import deliverystat
from app.models.identity import users
from app.models.orders import orders
from app.models.catalog import products
from app.models.idempotency import IdempotencyKey


class OrderRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_available_product(self, product_id: str, rep_id: str):
        result = await self.session.execute(
            select(products).where(
                products.product_id == product_id,
                products.rep_id == rep_id,
                products.is_available.is_(True),
            )
        )
        return result.scalar_one_or_none()

    async def get_idempotency_key(self, caller_user_id: str, key: str):
        result = await self.session.execute(
            select(IdempotencyKey).where(
                IdempotencyKey.caller_user_id == caller_user_id,
                IdempotencyKey.idempotency_key == key,
            )
        )
        return result.scalar_one_or_none()

    def add_order(self, order: orders) -> orders:
        self.session.add(order)
        return order

    def add_idempotency_key(self, key: IdempotencyKey) -> IdempotencyKey:
        self.session.add(key)
        return key

    async def list_pending_delivery(
        self,
        student_id: str,
        offset: int = 0,
        limit: int = 10,
    ):
        rep = aliased(users)
        statement = (
            select(orders, rep.full_name)
            .join(rep, rep.user_id == orders.rep_id)
            .where(
                orders.student_id == student_id,
                orders.delivery_status == deliverystat.awaiting_delivery,
            )
            .order_by(orders.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
        result = await self.session.execute(statement)
        return result.all()

    async def list_rep_orders(
        self,
        rep_id: str,
        offset: int = 0,
        limit: int = 10,
    ):
        student = aliased(users)
        statement = (
            select(orders, student.full_name, student.matric_number)
            .join(student, student.user_id == orders.student_id)
            .where(orders.rep_id == rep_id)
            .order_by(orders.created_at.desc())
            .offset(offset)
            .limit(limit)
        )
        result = await self.session.execute(statement)
        return result.all()

    async def get_order_for_update(self, order_id: str):
        result = await self.session.execute(
            select(orders)
            .where(orders.order_id == order_id)
            .with_for_update()
        )
        return result.scalar_one_or_none()
