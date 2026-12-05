"""Paystack bank-recipient and transfer API adapter.

This adapter performs no calls by itself. Application services must reserve
rep proceeds before initiating a transfer and reconcile the result by reference.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
import re
from typing import Any

import httpx

from app.core.config import settings


class PaystackTransferRejectedError(RuntimeError):
    """Paystack returned a definitive rejection for a transfer operation."""

    def __init__(self, message: str, status_code: int | None = None):
        self.status_code = status_code
        super().__init__(message[:200])


class PaystackTransferOutcomeUnknownError(RuntimeError):
    """A provider request may have been accepted, but its result is unknown."""


@dataclass(frozen=True, slots=True)
class ResolvedBankAccount:
    account_number: str
    account_name: str
    bank_id: int | None


@dataclass(frozen=True, slots=True)
class TransferRecipient:
    recipient_code: str
    account_name: str
    bank_name: str
    account_number_last4: str


@dataclass(frozen=True, slots=True)
class TransferInitiation:
    reference: str
    status: str
    transfer_code: str | None
    amount_kobo: int


@dataclass(frozen=True, slots=True)
class VerifiedTransfer:
    reference: str
    status: str
    amount_kobo: int
    fee_charged_kobo: int | None
    transfer_code: str | None
    domain: str


@dataclass(frozen=True, slots=True)
class VerifiedTransferCharges:
    """Separate charge rows Paystack posts to its balance ledger."""

    transfer_fee_kobo: int | None
    stamp_duty_kobo: int | None


@dataclass(frozen=True, slots=True)
class Bank:
    name: str
    code: str
    bank_id: int | None


class PaystackTransfersClient:
    base_url = "https://api.paystack.co"

    async def get_balance(self, *, currency: str = "NGN") -> dict[str, int | str]:
        """Fetch the currently available Paystack balance for a currency."""
        body = await self._request("GET", "/balance")
        data = body.get("data")
        if not isinstance(data, list):
            raise PaystackTransferOutcomeUnknownError("invalid_balance_response")
        balance = next(
            (
                row.get("balance")
                for row in data
                if isinstance(row, dict) and row.get("currency") == currency
            ),
            None,
        )
        if type(balance) is not int or balance < 0:
            raise PaystackTransferOutcomeUnknownError("invalid_balance_response")
        return {"currency": currency, "balance_kobo": balance}

    async def get_transfer_charges(
        self, *, transfer_code: str, from_datetime: datetime
    ) -> VerifiedTransferCharges:
        """Find fee and stamp-duty debits posted for one transfer.

        Paystack's transfer success object can report ``fee_charged=0`` while
        the balance ledger posts the transfer charge later as a separate row.
        Match the ledger reason to the exact transfer code; never infer a fee
        from unrelated balance movement.
        """
        if not isinstance(transfer_code, str) or not transfer_code.strip():
            raise ValueError("A Paystack transfer code is required.")
        if from_datetime.tzinfo is None:
            raise ValueError("The transfer start time must include a timezone.")

        start = from_datetime.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        end = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        fee_reason = f"Charge for transfer: {transfer_code}".casefold()
        duty_reason = f"Stamp Duty for transfer: {transfer_code}".casefold()
        fee_differences: list[int] = []
        duty_differences: list[int] = []
        page = 1
        per_page = 100

        while page <= 100:
            body = await self._request(
                "GET",
                "/balance/ledger",
                params={
                    "from": start,
                    "to": end,
                    "page": page,
                    "perPage": per_page,
                },
            )
            rows = body.get("data")
            meta = body.get("meta")
            if not isinstance(rows, list) or not isinstance(meta, dict):
                raise PaystackTransferOutcomeUnknownError(
                    "invalid_balance_ledger_response"
                )
            page_count = meta.get("pageCount")
            if type(page_count) is not int or page_count < 0:
                raise PaystackTransferOutcomeUnknownError(
                    "invalid_balance_ledger_response"
                )
            for row in rows:
                if not isinstance(row, dict):
                    continue
                reason = row.get("reason")
                difference = row.get("difference")
                domain = row.get("domain")
                if (
                    not isinstance(reason, str)
                    or type(difference) is not int
                    or domain != "live"
                ):
                    continue
                normalized_reason = " ".join(reason.split()).casefold()
                if normalized_reason == fee_reason:
                    fee_differences.append(difference)
                elif normalized_reason == duty_reason:
                    duty_differences.append(difference)
            if page_count == 0 or page >= page_count:
                break
            page += 1
        else:
            # A truncated search is not evidence that the charge is absent.
            raise PaystackTransferOutcomeUnknownError(
                "balance_ledger_search_limit_reached"
            )

        fee = -sum(fee_differences) if fee_differences else None
        duty = -sum(duty_differences) if duty_differences else None
        if (fee is not None and fee < 0) or (duty is not None and duty < 0):
            raise PaystackTransferOutcomeUnknownError(
                "invalid_balance_ledger_charge"
            )
        return VerifiedTransferCharges(
            transfer_fee_kobo=fee,
            stamp_duty_kobo=duty,
        )

    async def list_banks(self) -> list[Bank]:
        body = await self._request(
            "GET", "/bank", params={"country": "nigeria", "currency": "NGN"}
        )
        data = body.get("data")
        if not isinstance(data, list):
            raise PaystackTransferOutcomeUnknownError("invalid_bank_list_response")
        banks: list[Bank] = []
        for item in data:
            if not isinstance(item, dict):
                continue
            name, code, bank_id = item.get("name"), item.get("code"), item.get("id")
            if not isinstance(name, str) or not isinstance(code, str):
                continue
            banks.append(Bank(name=name, code=code, bank_id=bank_id if type(bank_id) is int else None))
        return banks

    async def resolve_bank_account(
        self, *, account_number: str, bank_code: str
    ) -> ResolvedBankAccount:
        body = await self._request(
            "GET",
            "/bank/resolve",
            params={"account_number": account_number, "bank_code": bank_code},
        )
        data = self._data(body)
        resolved_number = data.get("account_number", account_number)
        account_name = data.get("account_name")
        if (
            resolved_number != account_number
            or not isinstance(account_name, str)
            or not account_name.strip()
        ):
            raise PaystackTransferOutcomeUnknownError(
                "invalid_account_resolution_response"
            )
        bank_id = data.get("bank_id")
        return ResolvedBankAccount(
            account_number=resolved_number,
            account_name=account_name.strip(),
            bank_id=bank_id if isinstance(bank_id, int) else None,
        )

    async def create_recipient(
        self,
        *,
        name: str,
        account_number: str,
        bank_code: str,
        email: str | None = None,
    ) -> TransferRecipient:
        payload: dict[str, Any] = {
            "type": "nuban",
            "name": name,
            "account_number": account_number,
            "bank_code": bank_code,
            "currency": "NGN",
        }
        if email:
            payload["email"] = email
        body = await self._request("POST", "/transferrecipient", json=payload)
        data = self._data(body)
        code = data.get("recipient_code")
        details = data.get("details") or {}
        account_name = details.get("account_name") or data.get("name")
        bank_name = details.get("bank_name")
        returned_number = details.get("account_number")
        if (
            not isinstance(code, str)
            or not code
            or not isinstance(account_name, str)
            or not account_name.strip()
            or not isinstance(bank_name, str)
            or not bank_name.strip()
            or returned_number != account_number
        ):
            raise PaystackTransferOutcomeUnknownError(
                "invalid_recipient_response"
            )
        return TransferRecipient(
            recipient_code=code,
            account_name=account_name.strip(),
            bank_name=bank_name.strip(),
            account_number_last4=account_number[-4:],
        )

    async def initiate_transfer(
        self,
        *,
        amount_kobo: int,
        recipient_code: str,
        reference: str,
        reason: str,
    ) -> TransferInitiation:
        if type(amount_kobo) is not int or amount_kobo <= 0:
            raise ValueError("Transfer amount must be positive integer kobo.")
        payload = {
            "source": "balance",
            "amount": amount_kobo,
            "recipient": recipient_code,
            "reference": reference,
            "reason": reason[:100],
            "currency": "NGN",
        }
        body = await self._request("POST", "/transfer", json=payload)
        data = self._data(body)
        returned_reference = data.get("reference")
        returned_amount = data.get("amount")
        status = data.get("status")
        transfer_code = data.get("transfer_code")
        if (
            returned_reference != reference
            or returned_amount != amount_kobo
            or status not in {"pending", "otp", "success"}
            or (transfer_code is not None and not isinstance(transfer_code, str))
        ):
            raise PaystackTransferOutcomeUnknownError(
                "invalid_transfer_initiation_response"
            )
        return TransferInitiation(
            reference=reference,
            status=status,
            transfer_code=transfer_code,
            amount_kobo=amount_kobo,
        )

    async def verify_transfer(self, reference: str) -> VerifiedTransfer:
        body = await self._request("GET", f"/transfer/verify/{reference}")
        data = self._data(body)
        returned_reference = data.get("reference")
        amount = data.get("amount")
        status = data.get("status")
        fee = data.get("fee_charged")
        transfer_code = data.get("transfer_code")
        domain = data.get("domain")
        secret_key = settings.PAYSTACK_SECRET_KEY or ""
        expected_domain = (
            "live" if secret_key.startswith("sk_live_")
            else "test" if secret_key.startswith("sk_test_")
            else None
        )
        if (
            returned_reference != reference
            or type(amount) is not int
            or status not in {"pending", "success", "failed", "reversed"}
            or (fee is not None and type(fee) is not int)
            or (transfer_code is not None and not isinstance(transfer_code, str))
            or domain not in {"test", "live"}
            or domain != expected_domain
        ):
            raise PaystackTransferOutcomeUnknownError(
                "invalid_transfer_verification_response"
            )
        return VerifiedTransfer(
            reference=reference,
            status=status,
            amount_kobo=amount,
            fee_charged_kobo=fee,
            transfer_code=transfer_code,
            domain=domain,
        )

    async def finalize_transfer(self, *, transfer_code: str, otp: str) -> TransferInitiation:
        body = await self._request(
            "POST",
            "/transfer/finalize_transfer",
            json={"transfer_code": transfer_code, "otp": otp},
        )
        data = self._data(body)
        reference = data.get("reference")
        amount = data.get("amount")
        status = data.get("status")
        returned_code = data.get("transfer_code")
        if (
            not isinstance(reference, str)
            or type(amount) is not int
            or status not in {"pending", "success", "otp"}
            or (returned_code is not None and not isinstance(returned_code, str))
        ):
            raise PaystackTransferOutcomeUnknownError("invalid_finalize_response")
        return TransferInitiation(
            reference=reference,
            status=status,
            transfer_code=returned_code or transfer_code,
            amount_kobo=amount,
        )

    async def _request(self, method: str, path: str, **kwargs) -> dict[str, Any]:
        secret_key = settings.PAYSTACK_SECRET_KEY
        if not secret_key:
            raise PaystackTransferOutcomeUnknownError("provider_not_configured")
        if (
            settings.APP_ENV.lower() != "production"
            and secret_key.startswith("sk_live_")
        ):
            raise PaystackTransferRejectedError(
                "live_payouts_disabled_outside_production"
            )
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                response = await client.request(
                    method,
                    f"{self.base_url}{path}",
                    headers={"Authorization": f"Bearer {secret_key}"},
                    **kwargs,
                )
        except httpx.HTTPError as exc:
            raise PaystackTransferOutcomeUnknownError(
                "provider_outcome_unknown"
            ) from exc

        try:
            body = response.json()
        except ValueError as exc:
            if response.status_code >= 500 or response.is_success:
                raise PaystackTransferOutcomeUnknownError(
                    "invalid_provider_response"
                ) from exc
            raise PaystackTransferRejectedError(
                "provider_rejected_request", response.status_code
            ) from exc

        if response.status_code >= 500:
            raise PaystackTransferOutcomeUnknownError("provider_outcome_unknown")
        if response.is_error or not isinstance(body, dict) or body.get("status") is not True:
            message = body.get("message") if isinstance(body, dict) else None
            safe_message = PaystackTransfersClient._safe_provider_message(
                message, kwargs.get("json")
            )
            raise PaystackTransferRejectedError(safe_message, response.status_code)
        return body

    @staticmethod
    def _safe_provider_message(message: object, request_body: object) -> str:
        if not isinstance(message, str) or not message.strip():
            return "provider_rejected_request"
        safe_message = " ".join(message.split())
        account_number = (
            request_body.get("account_number")
            if isinstance(request_body, dict)
            else None
        )
        if isinstance(account_number, str) and account_number:
            safe_message = re.sub(re.escape(account_number), "[redacted]", safe_message)
        safe_message = re.sub(r"\b\d{8,}\b", "[redacted]", safe_message)
        return safe_message[:200] or "provider_rejected_request"

    @staticmethod
    def _data(body: dict[str, Any]) -> dict[str, Any]:
        data = body.get("data")
        if not isinstance(data, dict):
            raise PaystackTransferOutcomeUnknownError("invalid_provider_response")
        return data
