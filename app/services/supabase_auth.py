"""Small GoTrue client for server-side Supabase Auth provisioning and sessions."""

import httpx

from app.core.config import settings


class SupabaseAuthError(RuntimeError):
    pass


class SupabaseAuthRejectedError(SupabaseAuthError):
    """Supabase definitively rejected an Auth operation with a 4xx response."""


def _url(path: str) -> str:
    if not settings.SUPABASE_URL:
        raise SupabaseAuthError("SUPABASE_URL is not configured")
    return f"{settings.SUPABASE_URL.rstrip('/')}/auth/v1/{path.lstrip('/')}"


def _admin_headers() -> dict[str, str]:
    key = settings.SUPABASE_SERVICE_ROLE_KEY
    if not key:
        raise SupabaseAuthError("SUPABASE_SERVICE_ROLE_KEY is not configured")
    return {"apikey": key, "Authorization": f"Bearer {key}"}


def _public_headers() -> dict[str, str]:
    key = settings.SUPABASE_ANON_KEY
    if not key:
        raise SupabaseAuthError("SUPABASE_ANON_KEY is not configured")
    return {"apikey": key, "Authorization": f"Bearer {key}"}


async def create_auth_user(
    *, email: str, password: str, metadata: dict | None = None
) -> str:
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post(
            _url("admin/users"),
            headers={**_admin_headers(), "Content-Type": "application/json"},
            json={
                "email": email,
                "password": password,
                "email_confirm": True,
                "user_metadata": metadata or {},
            },
        )
    if response.is_error:
        try:
            body = response.json()
        except ValueError:
            body = {}
        detail = body.get("msg") or body.get("message") or "Auth user creation failed"
        error_type = (
            SupabaseAuthRejectedError
            if 400 <= response.status_code < 500
            and response.status_code not in {408, 425, 429}
            else SupabaseAuthError
        )
        raise error_type(detail)
    return response.json()["id"]


async def list_auth_users(*, page: int = 1, per_page: int = 1000) -> list[dict]:
    """List a page of Auth users for trusted-server recovery operations."""
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.get(
            _url("admin/users"),
            headers=_admin_headers(),
            params={"page": page, "per_page": per_page},
        )
    if response.is_error:
        raise SupabaseAuthError("Could not list Supabase Auth users")
    body = response.json()
    users = body.get("users") if isinstance(body, dict) else None
    if not isinstance(users, list):
        raise SupabaseAuthError("Supabase Auth returned an invalid user list")
    return users


async def find_auth_user_by_provisioning_id(provisioning_id: str) -> dict | None:
    page = 1
    per_page = 1000
    while True:
        users = await list_auth_users(page=page, per_page=per_page)
        for user in users:
            metadata = user.get("user_metadata") or {}
            if metadata.get("campuspay_provisioning_id") == provisioning_id:
                return user
        if len(users) < per_page:
            return None
        page += 1


async def delete_auth_user(user_id: str) -> None:
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.delete(
            _url(f"admin/users/{user_id}"), headers=_admin_headers()
        )
    if response.is_error:
        raise SupabaseAuthError("Could not roll back Supabase Auth user creation")


async def sign_in(*, email: str, password: str) -> dict:
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post(
            _url("token?grant_type=password"),
            headers={**_public_headers(), "Content-Type": "application/json"},
            json={"email": email, "password": password},
        )
    if response.is_error:
        raise SupabaseAuthError("Invalid email or password")
    return response.json()


async def refresh_session(refresh_token: str) -> dict:
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post(
            _url("token?grant_type=refresh_token"),
            headers={**_public_headers(), "Content-Type": "application/json"},
            json={"refresh_token": refresh_token},
        )
    if response.is_error:
        raise SupabaseAuthError("Session has expired; please sign in again")
    return response.json()


async def sign_out(access_token: str) -> None:
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post(
            _url("logout"),
            headers={**_public_headers(), "Authorization": f"Bearer {access_token}"},
        )
    if response.is_error:
        raise SupabaseAuthError("Could not revoke Supabase session")
