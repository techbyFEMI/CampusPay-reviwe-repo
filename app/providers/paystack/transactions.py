"""Paystack transaction verification API adapter."""

from typing import Any
from urllib.parse import quote

import httpx

from app.core.config import settings


class PaystackTransactionVerificationError(RuntimeError):
    """Paystack could not authoritatively verify a transaction."""


class PaystackTransactionsClient:
    base_url = "https://api.paystack.co"

    async def verify(self, reference: str) -> dict[str, Any]:
        secret_key = settings.PAYSTACK_SECRET_KEY
        if not secret_key:
            raise PaystackTransactionVerificationError("provider_not_configured")
        if secret_key.startswith("sk_live_"):
            expected_domain = "live"
        elif secret_key.startswith("sk_test_"):
            expected_domain = "test"
        else:
            raise PaystackTransactionVerificationError("invalid_provider_key")
        if not isinstance(reference, str) or not reference.strip():
            raise PaystackTransactionVerificationError("invalid_reference")

        try:
            async with httpx.AsyncClient(timeout=10) as client:
                response = await client.get(
                    f"{self.base_url}/transaction/verify/{quote(reference, safe='')}",
                    headers={"Authorization": f"Bearer {secret_key}"},
                )
        except httpx.HTTPError as exc:
            raise PaystackTransactionVerificationError(
                "provider_verification_unavailable"
            ) from exc

        try:
            body = response.json()
        except ValueError as exc:
            raise PaystackTransactionVerificationError(
                "invalid_provider_response"
            ) from exc
        if (
            response.is_error
            or not isinstance(body, dict)
            or body.get("status") is not True
            or not isinstance(body.get("data"), dict)
        ):
            raise PaystackTransactionVerificationError(
                "provider_verification_failed"
            )
        transaction = body["data"]
        if transaction.get("domain") != expected_domain:
            raise PaystackTransactionVerificationError(
                "provider_environment_mismatch"
            )
        return transaction
