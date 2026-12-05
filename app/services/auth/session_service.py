"""Authentication login and Supabase session use cases."""

from app.repositories.user import UserRepository
from app.services.supabase_auth import (
    SupabaseAuthError,
    refresh_session,
    sign_in,
    sign_out,
)

class AuthSessionService:

    def __init__(self, user_repository: UserRepository):
        self.user_repository = user_repository

    async def login_matric(self, matric_number: str, password: str) -> dict:
        matric = matric_number.strip().upper()
        user = await self.user_repository.get_user_by_matric_number(matric)
        if user is None or not user.email:
            raise ValueError("Invalid matriculation number or password.")
        try:
            session = await sign_in(email=user.email, password=password)
        except SupabaseAuthError as exc:
            raise ValueError("Invalid matriculation number or password.") from exc
        return {
            **session,
            "user_id": user.user_id,
            "role": user.role.value,
            "full_name": user.full_name,
            "matric_number": user.matric_number,
        }

class SupabaseSessionService:
    """Application service for Supabase session operations."""

    async def login(self, email: str, password: str) -> dict:
        return await sign_in(email=email, password=password)

    async def refresh(self, refresh_token: str) -> dict:
        return await refresh_session(refresh_token)

    async def logout(self, access_token: str) -> None:
        await sign_out(access_token)
