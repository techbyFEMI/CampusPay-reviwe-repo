from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.catalog import products
from app.models.enums import approles
from app.models.identity import users


class CatalogRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def list_reps(self):
        statement = select(users).where(
            users.role.in_((approles.Rep, approles.Admin))
        )
        statement = statement.order_by(users.full_name.asc())
        result = await self.session.execute(statement)
        return result.scalars().all()

    async def list_department_products(
        self, department_id: str, offset: int = 0, limit: int = 20
    ):
        statement = (
            select(
                products,
                users.user_id,
                users.full_name,
                users.rep_location,
                users.rep_cover_image_url,
            )
            .join(users, users.user_id == products.rep_id)
            .where(
                users.department_id == department_id,
                users.role == approles.Rep,
                products.is_available.is_(True),
            )
            .order_by(products.name.asc(), users.full_name.asc(), products.product_id.asc())
            .offset(offset)
            .limit(limit)
        )
        result = await self.session.execute(statement)
        return result.all()

    async def get_product_by_id(self, product_id: str):
        result = await self.session.execute(
            select(products).where(products.product_id == product_id)
        )
        return result.scalar_one_or_none()

    async def add_product(self, product: products):
        self.session.add(product)
        await self.session.flush()
        return product

    async def delete_product(self, product: products) -> None:
        await self.session.delete(product)
