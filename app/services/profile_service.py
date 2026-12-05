import asyncio

import bcrypt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.identity import DepartmentSession, departments
from app.repositories.user import UserRepository
from app.schemas.profile import ProfileResponse, SetPinRequest
from app.services.errors import InvalidTransactionPinError, UserNotFoundError


class ProfileService:
    def __init__(self, session: AsyncSession, user_repository: UserRepository):
        self.session = session
        self.user_repository = user_repository

    async def get_profile(self, user_id: str) -> ProfileResponse:
        user = await self.user_repository.get_user_by_id(user_id)
        if user is None:
            raise UserNotFoundError("User profile not found")
        department = None
        department_session = None
        if user.department_id:
            result = await self.session.execute(
                select(departments).where(
                    departments.department_id == user.department_id
                )
            )
            department = result.scalar_one_or_none()
            if department and department.session_id:
                department_session = await self.session.get(
                    DepartmentSession, department.session_id
                )
        return ProfileResponse(
            user_id=user.user_id,
            full_name=user.full_name,
            email=user.email or "",
            phone=user.phone,
            role=user.role.value,
            has_transaction_pin=user.transaction_pin_hash is not None,
            department_code=department.code if department else None,
            department_name=department.name if department else None,
            department_session=department_session.name if department_session else None,
        )

    async def set_transaction_pin(self, user_id: str, body: SetPinRequest) -> dict[str, str]:
        user = await self.user_repository.get_user_by_id(user_id, for_update=True)
        if user is None:
            raise UserNotFoundError("User not found")
        if user.transaction_pin_hash:
            valid = body.current_pin is not None and await asyncio.to_thread(
                bcrypt.checkpw,
                body.current_pin.encode(),
                user.transaction_pin_hash.encode(),
            )
            if not valid:
                raise InvalidTransactionPinError(
                    "Enter your current PIN before choosing a new one."
                )
        pin_hash = await asyncio.to_thread(
            bcrypt.hashpw, body.pin.encode(), bcrypt.gensalt()
        )
        user.transaction_pin_hash = pin_hash.decode()
        await self.session.commit()
        return {"message": "Transaction PIN set successfully"}
