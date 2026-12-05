"""Coordinate durable, consent-based DVA assignment after account creation."""

import logging

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.enums import accstatus, approles, dva_provisioning_status
from app.models.identity import accounts, users
from app.models.provisioning import AccountProvisioning
from app.providers.paystack.dva import (
    PaystackDVAClient,
    PaystackDVAOutcomeUnknownError,
    PaystackDVARejectedError,
)
from app.repositories.accounts import AccountRepository
from app.services.paystack_customer import build_dva_assignment_payload


logger = logging.getLogger(__name__)
_ASSIGNMENT_QUEUED = "assignment_queued"


class DVAProvisioningService:
    def __init__(
        self,
        session: AsyncSession,
        repository: AccountRepository,
        provider: PaystackDVAClient | None = None,
    ):
        self.session = session
        self.repository = repository
        self.provider = provider or PaystackDVAClient()

    async def ensure_for_user(
        self, user: users, provisioning: AccountProvisioning
    ) -> accounts:
        if user.role != approles.Student:
            raise ValueError("Only student accounts are eligible for dedicated virtual accounts.")
        if (
            not provisioning.dva_consent
            or provisioning.dva_consent_at is None
            or not provisioning.dva_consent_version
        ):
            raise ValueError("Recorded customer consent is required for DVA assignment.")

        account = await self.repository.get_by_owner(user.user_id, for_update=True)
        if account is not None:
            if self._can_retry_without_duplicate(account):
                account.dva_status = dva_provisioning_status.pending
                account.provider_error = _ASSIGNMENT_QUEUED
                await self.session.commit()
            return account

        account = accounts(
            owner_user_id=user.user_id,
            account_reference=f"campuspay-dva:{user.user_id}",
            status=accstatus.active,
            dva_status=dva_provisioning_status.pending,
            provider_error=_ASSIGNMENT_QUEUED,
        )
        self.repository.add(account)
        try:
            await self.session.commit()
        except IntegrityError:
            await self.session.rollback()
            existing = await self.repository.get_by_owner(user.user_id)
            if existing is None:
                raise
            return existing

        return account

    async def process_queued_assignment(self, user: users) -> bool:
        """Submit a durably queued assignment outside the account HTTP request."""
        if user.role != approles.Student:
            account = await self.repository.get_by_owner(user.user_id, for_update=True)
            if (
                account is not None
                and account.dva_status == dva_provisioning_status.pending
                and account.provider_error == _ASSIGNMENT_QUEUED
            ):
                account.dva_status = dva_provisioning_status.review_required
                account.provider_error = "role_not_eligible"
                await self.session.commit()
            logger.warning(
                "dva_assignment_skipped_for_ineligible_role",
                extra={"user_id": user.user_id},
            )
            return False

        account = await self.repository.get_by_owner(user.user_id, for_update=True)
        if (
            account is None
            or account.dva_status != dva_provisioning_status.pending
            or account.provider_error != _ASSIGNMENT_QUEUED
        ):
            return False

        # _request_assignment commits this cleared marker before making the
        # external request. If the process then dies, the outcome is ambiguous
        # and the ordinary login retry will not submit a second assignment.
        account.provider_error = None
        await self._request_assignment(account, user)
        return True

    async def _request_assignment(self, account: accounts, user: users) -> None:
        preferred_bank = settings.PAYSTACK_DVA_PREFERRED_BANK
        if not preferred_bank:
            account.dva_status = dva_provisioning_status.review_required
            account.provider_error = "preferred_bank_not_configured"
            await self.session.commit()
            return
        if not settings.PAYSTACK_SECRET_KEY:
            account.dva_status = dva_provisioning_status.review_required
            account.provider_error = "provider_not_configured"
            await self.session.commit()
            return

        # Persist the attempt boundary before the external side effect. If this
        # process exits after Paystack accepts it, a later claim retry sees the
        # pending record and will not submit a second assignment.
        account.dva_status = dva_provisioning_status.pending
        account.provider_error = None
        await self.session.commit()

        try:
            payload = build_dva_assignment_payload(
                full_name=user.full_name,
                email=user.email or "",
                phone=user.phone or "",
                preferred_bank=preferred_bank,
            )
            await self.provider.assign(payload)
            account.provider_error = None
        except PaystackDVARejectedError as exc:
            account.dva_status = dva_provisioning_status.failed
            account.provider_error = str(exc)
        except PaystackDVAOutcomeUnknownError as exc:
            account.dva_status = dva_provisioning_status.review_required
            account.provider_error = str(exc)
        except ValueError:
            account.dva_status = dva_provisioning_status.failed
            account.provider_error = "invalid_customer_details"
        except Exception:
            logger.exception("Unexpected error during Paystack DVA assignment")
            account.dva_status = dva_provisioning_status.review_required
            account.provider_error = "provider_outcome_unknown"
        await self.session.commit()

    @staticmethod
    def _can_retry_without_duplicate(account: accounts) -> bool:
        is_configuration_recovery = (
            account.dva_status == dva_provisioning_status.review_required
            and account.provider_error
            in {"preferred_bank_not_configured", "provider_not_configured"}
        )
        # A definitive Paystack rejection means the provider returned a failure
        # response; unlike a timeout or 5xx, it is safe for an operator to retry
        # through the protected rep-bootstrap route and inspect the new reason.
        # This also recovers older rows with only "provider_rejected_assignment".
        is_definitive_rejection = (
            account.dva_status == dva_provisioning_status.failed
            and isinstance(account.provider_error, str)
            and account.provider_error.startswith("provider_rejected_assignment")
        )
        return is_configuration_recovery or is_definitive_rejection
