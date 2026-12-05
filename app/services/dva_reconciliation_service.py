"""Safely reconcile an existing Paystack DVA into its CampusPay owner record."""

from datetime import datetime, timezone

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.enums import dva_provisioning_status
from app.repositories.accounts import AccountRepository
from app.repositories.user import UserRepository
from app.providers.paystack.dva import (
    PaystackDVAClient,
    PaystackDVAFetchError,
    PaystackDVAOutcomeUnknownError,
)


class DVAReconciliationError(RuntimeError):
    def __init__(self, detail: str, status_code: int = 409):
        self.status_code = status_code
        super().__init__(detail)


class DVAReconciliationService:
    def __init__(
        self,
        session: AsyncSession,
        account_repository: AccountRepository,
        user_repository: UserRepository,
        provider: PaystackDVAClient | None = None,
    ):
        self.session = session
        self.account_repository = account_repository
        self.user_repository = user_repository
        self.provider = provider or PaystackDVAClient()

    async def reconcile(self, *, user_id: str, provider_dva_id: int) -> dict:
        try:
            provider_account = await self.provider.fetch(provider_dva_id)
        except PaystackDVAFetchError as exc:
            status_code = 404 if exc.status_code == 404 else 502
            detail = (
                "Paystack DVA was not found."
                if status_code == 404
                else "Paystack could not fetch the DVA."
            )
            raise DVAReconciliationError(detail, status_code=status_code) from exc
        except PaystackDVAOutcomeUnknownError as exc:
            raise DVAReconciliationError(
                "Could not confirm the provider account. Retry reconciliation later.",
                status_code=502,
            ) from exc

        provider_fields = self._validated_provider_fields(
            provider_account, provider_dva_id
        )
        user = await self.user_repository.get_user_by_id(user_id, for_update=True)
        if user is None:
            raise DVAReconciliationError("CampusPay user was not found.", status_code=404)
        account = await self.account_repository.get_by_owner(user_id, for_update=True)
        if account is None:
            raise DVAReconciliationError(
                "CampusPay account record was not found.", status_code=404
            )

        self._verify_customer_matches_user(provider_fields, user)
        await self._ensure_provider_identity_is_unclaimed(account, provider_fields)
        self._ensure_no_conflicting_assignment(account, provider_fields)

        account.provider_customer_code = provider_fields["customer_code"]
        account.provider_dva_id = provider_fields["provider_dva_id"]
        account.bank_account_number = provider_fields["account_number"]
        account.bank_name = provider_fields["bank_name"]
        account.dva_status = dva_provisioning_status.assigned
        account.provider_error = None
        account.assigned_at = provider_fields["assigned_at"]
        try:
            await self.session.commit()
        except IntegrityError as exc:
            await self.session.rollback()
            raise DVAReconciliationError(
                "The provider account is already linked to another CampusPay account."
            ) from exc
        await self.session.refresh(account)
        return {
            "user_id": user.user_id,
            "dva_status": account.dva_status.value,
            "bank_account_number": account.bank_account_number,
            "bank_name": account.bank_name,
        }

    async def _ensure_provider_identity_is_unclaimed(self, account, fields) -> None:
        customer_account = await self.account_repository.get_by_customer_code(
            fields["customer_code"], for_update=True
        )
        dva_account = await self.account_repository.get_by_provider_dva_id(
            fields["provider_dva_id"], for_update=True
        )
        if customer_account is not None and customer_account.dva_id != account.dva_id:
            raise DVAReconciliationError(
                "The Paystack customer is already linked to another CampusPay account."
            )
        if dva_account is not None and dva_account.dva_id != account.dva_id:
            raise DVAReconciliationError(
                "The Paystack DVA is already linked to another CampusPay account."
            )

    @staticmethod
    def _validated_provider_fields(data: dict, requested_id: int) -> dict:
        customer = data.get("customer") or {}
        bank = data.get("bank") or {}
        account_id = data.get("id")
        customer_code = customer.get("customer_code")
        email = customer.get("email")
        first_name = customer.get("first_name")
        last_name = customer.get("last_name")
        phone = customer.get("international_format_phone") or customer.get("phone")
        account_number = data.get("account_number")
        bank_name = bank.get("name")
        domain = customer.get("domain") or data.get("domain")
        expected_domain = "test" if (settings.PAYSTACK_SECRET_KEY or "").startswith(
            "sk_test_"
        ) else "live"

        if str(account_id) != str(requested_id):
            raise DVAReconciliationError("Paystack returned a different DVA ID.")
        if data.get("active") is not True or data.get("assigned") is not True:
            raise DVAReconciliationError("The Paystack DVA is not active and assigned.")
        if domain is not None and domain != expected_domain:
            raise DVAReconciliationError(
                "The Paystack DVA environment does not match the configured API key."
            )
        if not all(
            isinstance(value, str) and value.strip()
            for value in (
                customer_code,
                email,
                first_name,
                last_name,
                phone,
                account_number,
                bank_name,
            )
        ):
            raise DVAReconciliationError(
                "Paystack returned incomplete DVA or customer details."
            )
        return {
            "customer_code": customer_code.strip(),
            "email": email.strip().lower(),
            "first_name": first_name.strip().casefold(),
            "last_name": last_name.strip().casefold(),
            "phone": phone.strip(),
            "provider_dva_id": str(account_id),
            "account_number": account_number.strip(),
            "bank_name": bank_name.strip(),
            "assigned_at": DVAReconciliationService._parse_assigned_at(data),
        }

    @staticmethod
    def _verify_customer_matches_user(fields: dict, user) -> None:
        if not user.email or fields["email"] != user.email.strip().lower():
            raise DVAReconciliationError(
                "The Paystack customer email does not match the CampusPay user."
            )
        name_parts = (user.full_name or "").split()
        if (
            len(name_parts) < 2
            or fields["first_name"] != name_parts[0].casefold()
            or fields["last_name"] != name_parts[-1].casefold()
        ):
            raise DVAReconciliationError(
                "The Paystack customer name does not match the CampusPay user."
            )
        provider_phone = "".join(char for char in fields["phone"] if char.isdigit())
        campuspay_phone = "".join(char for char in (user.phone or "") if char.isdigit())
        if not campuspay_phone or provider_phone != campuspay_phone:
            raise DVAReconciliationError(
                "The Paystack customer phone does not match the CampusPay user."
            )

    @staticmethod
    def _ensure_no_conflicting_assignment(account, fields) -> None:
        existing_values = (
            (account.provider_customer_code, fields["customer_code"]),
            (account.provider_dva_id, fields["provider_dva_id"]),
            (account.bank_account_number, fields["account_number"]),
        )
        if any(old and old != new for old, new in existing_values):
            raise DVAReconciliationError(
                "CampusPay already has conflicting provider account details."
            )

    @staticmethod
    def _parse_assigned_at(data: dict) -> datetime:
        assignment = data.get("assignment") or {}
        value = assignment.get("assigned_at") or data.get("created_at")
        if isinstance(value, str):
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
            except ValueError:
                pass
        return datetime.now(timezone.utc)
