"""Paystack API adapter for dedicated virtual account assignment."""

import re

import httpx

from app.core.config import settings


class PaystackDVARejectedError(RuntimeError):
    """Paystack definitively rejected an assignment request."""

    def __init__(self, reason: str, status_code: int | None = None):
        self.reason = reason
        self.status_code = status_code
        status = f"http_{status_code}" if status_code is not None else "http_unknown"
        super().__init__(f"provider_rejected_assignment:{status}:{reason}")


class PaystackDVAOutcomeUnknownError(RuntimeError):
    """The request may have reached Paystack, but its result is unknown."""


class PaystackDVAFetchError(RuntimeError):
    """Paystack could not return the requested dedicated account."""

    def __init__(self, status_code: int):
        self.status_code = status_code
        super().__init__("provider_dva_fetch_failed")


class PaystackDVAClient:
    endpoint = "https://api.paystack.co/dedicated_account/assign"
    dedicated_accounts_endpoint = "https://api.paystack.co/dedicated_account"

    @staticmethod
    def _safe_rejection_reason(body: object, payload: dict[str, str]) -> str:
        """Keep Paystack's useful error text without persisting customer PII."""
        message = body.get("message") if isinstance(body, dict) else None
        if not isinstance(message, str) or not message.strip():
            return "no_provider_message"

        safe_message = re.sub(r"[\r\n\t]+", " ", message).strip()
        for field in ("email", "phone", "first_name", "middle_name", "last_name"):
            value = payload.get(field)
            if value:
                safe_message = re.sub(
                    re.escape(value), "[redacted]", safe_message, flags=re.IGNORECASE
                )
        safe_message = re.sub(r"\b\d{8,}\b", "[redacted]", safe_message)
        return safe_message[:200] or "no_provider_message"

    async def assign(self, payload: dict[str, str]) -> None:
        secret_key = settings.PAYSTACK_SECRET_KEY
        if not secret_key:
            raise PaystackDVAOutcomeUnknownError("provider_not_configured")
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                response = await client.post(
                    self.endpoint,
                    headers={"Authorization": f"Bearer {secret_key}"},
                    json=payload,
                )
        except httpx.HTTPError as exc:
            raise PaystackDVAOutcomeUnknownError("provider_outcome_unknown") from exc

        if response.status_code >= 500:
            raise PaystackDVAOutcomeUnknownError("provider_outcome_unknown")
        try:
            body = response.json()
        except ValueError as exc:
            raise PaystackDVAOutcomeUnknownError("invalid_provider_response") from exc
        if (
            response.is_error
            or not isinstance(body, dict)
            or body.get("status") is not True
        ):
            reason = self._safe_rejection_reason(body, payload)
            raise PaystackDVARejectedError(reason, response.status_code)

    async def fetch(self, dedicated_account_id: int) -> dict:
        """Fetch an existing DVA without creating or changing provider state."""
        secret_key = settings.PAYSTACK_SECRET_KEY
        if not secret_key:
            raise PaystackDVAOutcomeUnknownError("provider_not_configured")
        if isinstance(dedicated_account_id, bool) or dedicated_account_id <= 0:
            raise ValueError("A positive Paystack DVA ID is required.")

        try:
            async with httpx.AsyncClient(timeout=20) as client:
                response = await client.get(
                    f"{self.dedicated_accounts_endpoint}/{dedicated_account_id}",
                    headers={"Authorization": f"Bearer {secret_key}"},
                )
        except httpx.HTTPError as exc:
            raise PaystackDVAOutcomeUnknownError(
                "provider_fetch_outcome_unknown"
            ) from exc

        if response.status_code >= 500:
            raise PaystackDVAOutcomeUnknownError("provider_fetch_outcome_unknown")
        try:
            body = response.json()
        except ValueError as exc:
            raise PaystackDVAOutcomeUnknownError("invalid_provider_response") from exc

        if (
            response.is_error
            or not isinstance(body, dict)
            or body.get("status") is not True
        ):
            raise PaystackDVAFetchError(response.status_code)
        data = body.get("data")
        if not isinstance(data, dict):
            raise PaystackDVAOutcomeUnknownError("invalid_provider_response")
        return data
