from sqlalchemy.ext.asyncio import AsyncSession

from app.models.catalog import products
from app.models.enums import approles
from app.repositories.catalog import CatalogRepository
from app.repositories.user import UserRepository
from app.schemas.catalog import (
    DepartmentCatalogProduct,
    ProductCreateRequest,
    ProductResponse,
    ProductUpdateRequest,
    RepSummary,
)
from app.services.errors import (
    AccessDeniedError,
    ProductNotFoundError,
    ProductOwnershipError,
    UserNotFoundError,
    UserDepartmentNotFoundError,
)


class CatalogService:
    def __init__(
        self,
        session: AsyncSession,
        catalog_repository: CatalogRepository,
        user_repository: UserRepository,
    ):
        self.session = session
        self.catalog_repository = catalog_repository
        self.user_repository = user_repository

    async def list_reps(self) -> list[RepSummary]:
        reps = await self.catalog_repository.list_reps()
        return [
            RepSummary(
                rep_id=rep.user_id,
                name=rep.full_name,
                location=rep.rep_location,
                phone=rep.phone,
                cover_image_url=rep.rep_cover_image_url,
            )
            for rep in reps
        ]

    async def list_department_products(
        self, user_id: str, offset: int = 0, limit: int = 20
    ) -> list[DepartmentCatalogProduct]:
        student = await self.user_repository.get_user_by_id(user_id)
        if student is None:
            raise UserNotFoundError("User not found")
        if student.role != approles.Student:
            raise AccessDeniedError("Student access required")
        if not student.department_id:
            raise UserDepartmentNotFoundError("Student department is not configured")

        rows = await self.catalog_repository.list_department_products(
            department_id=student.department_id,
            offset=offset,
            limit=limit,
        )
        return [
            DepartmentCatalogProduct(
                product_id=product.product_id,
                name=product.name,
                description=product.description,
                price_kobo=product.price_kobo,
                image_url=product.image_url,
                rep_id=rep_id,
                rep_name=rep_name,
                rep_location=rep_location,
                rep_cover_image_url=rep_cover_image_url,
            )
            for (
                product,
                rep_id,
                rep_name,
                rep_location,
                rep_cover_image_url,
            ) in rows
        ]

    async def create_product(
        self, user_id: str, body: ProductCreateRequest
    ) -> ProductResponse:
        rep = await self._get_rep_account(user_id)
        product = products(
            rep_id=rep.user_id,
            name=body.name,
            description=body.description,
            price_kobo=body.price_kobo,
            image_url=body.image_url,
            is_available=True,
        )
        await self.catalog_repository.add_product(product)
        await self.session.commit()
        await self.session.refresh(product)
        return ProductResponse.model_validate(product)

    async def update_product(
        self, user_id: str, product_id: str, body: ProductUpdateRequest
    ) -> ProductResponse:
        rep = await self._get_rep_account(user_id)
        product = await self.catalog_repository.get_product_by_id(product_id)
        if product is None:
            raise ProductNotFoundError("Product not found")
        if product.rep_id != rep.user_id:
            raise ProductOwnershipError("You do not own this product")

        changes = body.model_dump(exclude_unset=True)
        for field, value in changes.items():
            if value is not None:
                setattr(product, field, value)

        await self.session.commit()
        await self.session.refresh(product)
        return ProductResponse.model_validate(product)

    async def delete_product(self, user_id: str, product_id: str) -> None:
        rep = await self._get_rep_account(user_id)
        product = await self.catalog_repository.get_product_by_id(product_id)
        if product is None:
            raise ProductNotFoundError("Product not found")
        if product.rep_id != rep.user_id:
            raise ProductOwnershipError("You do not own this product")

        await self.catalog_repository.delete_product(product)
        await self.session.commit()

    async def _get_rep_account(self, user_id: str):
        user = await self.user_repository.get_user_by_id(user_id)
        if user is None:
            raise UserNotFoundError("User not found")
        if user.role not in (approles.Rep, approles.Admin):
            raise AccessDeniedError("Representative or Admin access required")
        return user
