"""Shared durable account and Supabase identity provisioning steps."""

import httpx
from datetime import datetime, timezone

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import approles, provisioningstat
from app.models.identity import departments, rosters, users
from app.models.provisioning import AccountProvisioning
from app.repositories.provisioning import ProvisioningRepository
from app.repositories.roster import RosterRepository
from app.repositories.user import UserRepository
from app.repositories.wallet import WalletRepository
from app.services.paystack_customer import split_paystack_name
from app.services.supabase_auth import (
    SupabaseAuthError,
    SupabaseAuthRejectedError,
    create_auth_user,
    find_auth_user_by_provisioning_id,
)


DVA_CONSENT_VERSION = "dva-v1"


class AccountProvisioningService:
    def __init__(
        self,
        session: AsyncSession,
        provisioning_repository: ProvisioningRepository,
        roster_repository: RosterRepository,
        user_repository: UserRepository,
        wallet_repository: WalletRepository,
    ) -> None:
        self.session = session
        self.provisioning_repository = provisioning_repository
        self.roster_repository = roster_repository
        self.user_repository = user_repository
        self.wallet_repository = wallet_repository

    async def reserve_account(
        self,
        *,
        matric_number: str,
        full_name: str,
        email: str,
        phone: str | None,
        dva_consent: bool,
        role: approles,
        department: departments,
    ) -> AccountProvisioning:
        if not phone:
            raise ValueError("A phone number is required.")
        if role == approles.Student and not dva_consent:
            raise ValueError("Student consent is required to create a Paystack DVA.")
        if role != approles.Student:
            dva_consent = False
        split_paystack_name(full_name)
        record = await self.provisioning_repository.get_by_matric(
            matric_number, for_update=True
        )
        if record is None:
            record = await self._create_provisioning_reservation(
                matric_number,
                full_name,
                email,
                phone,
                dva_consent,
                role,
                department,
            )
        details_updated = await self._validate_provisioning_request(
            record,
            full_name,
            email,
            phone,
            dva_consent,
            role,
            department.department_id,
        )
        record.attempts += 1
        record.last_error = None
        if details_updated:
            await self.session.commit()
        else:
            await self.session.flush()
        return record

    async def _create_provisioning_reservation(
        self,
        matric_number: str,
        full_name: str,
        email: str,
        phone: str | None,
        dva_consent: bool,
        role: approles,
        department: departments,
    ) -> AccountProvisioning:
        if role == approles.Student and (not phone or not dva_consent):
            raise ValueError("Phone number and consent are required to create a Paystack DVA.")
        await self._ensure_identity_details_are_available(matric_number, email, phone)
        record = AccountProvisioning(
            matric_number=matric_number,
            department_id=department.department_id,
            role=role,
            full_name=full_name,
            email=email,
            phone=phone,
            dva_consent=dva_consent,
            dva_consent_at=datetime.now(timezone.utc) if dva_consent else None,
            dva_consent_version=DVA_CONSENT_VERSION if dva_consent else None,
            status=provisioningstat.pending,
        )
        self.provisioning_repository.add(record)
        try:
            await self.session.commit()
        except IntegrityError:
            await self.session.rollback()
            return await self._get_conflicting_provisioning(matric_number, email)
        return await self.provisioning_repository.get_by_matric(
            matric_number, for_update=True
        )

    async def _ensure_identity_details_are_available(
        self, matric_number: str, email: str, phone: str | None
    ) -> None:
        if await self.user_repository.get_user_by_matric_number(matric_number):
            raise ValueError("An account already exists for this matriculation number.")
        if await self.user_repository.get_user_by_email(email):
            raise ValueError("A user with that email already exists.")
        if phone and await self.user_repository.get_user_by_phone(phone):
            raise ValueError("A user with that phone number already exists.")

    async def _get_conflicting_provisioning(
        self, matric_number: str, email: str
    ) -> AccountProvisioning:
        record = await self.provisioning_repository.get_by_matric(
            matric_number, for_update=True
        )
        if record is not None:
            return record
        if await self.provisioning_repository.get_by_email(email):
            raise ValueError("This email is already reserved by another account setup.")
        raise RuntimeError("A conflicting provisioning record could not be found.")

    async def _validate_provisioning_request(
        self,
        record: AccountProvisioning,
        full_name: str,
        email: str,
        phone: str | None,
        dva_consent: bool,
        role: approles,
        department_id: str,
    ) -> bool:
        if record.status == provisioningstat.cleanup_required:
            raise ValueError("This account setup needs support review before retrying.")

        legacy_rep_consent_cleared = False
        if role != approles.Student and record.dva_consent:
            # Older rep bootstrap required DVA consent. Remove that stale
            # consent so reps cannot be queued for DVA assignment again.
            record.dva_consent = False
            record.dva_consent_at = None
            record.dva_consent_version = None
            legacy_rep_consent_cleared = True

        matches = (
            record.full_name == full_name
            and record.email == email
            and record.phone == phone
            and record.dva_consent == dva_consent
            and record.role == role
            and record.department_id == department_id
        )
        if matches:
            return legacy_rep_consent_cleared

        can_update_rejected_reservation = (
            record.auth_user_id is None
            and record.status == provisioningstat.pending
            and record.last_error == "auth_identity_rejected"
            and record.role == role
            and record.department_id == department_id
        )
        if not can_update_rejected_reservation:
            raise ValueError(
                "A provisioning attempt already exists for this matriculation number "
                "and is still being recovered. Retry with the same account details."
            )

        email_reservation = await self.provisioning_repository.get_by_email(email)
        if email_reservation and email_reservation.provisioning_id != record.provisioning_id:
            raise ValueError("This email is already reserved by another account setup.")
        await self._ensure_identity_details_are_available(
            record.matric_number, email, phone
        )
        record.full_name = full_name
        record.email = email
        record.phone = phone
        record.dva_consent = dva_consent
        record.dva_consent_at = datetime.now(timezone.utc) if dva_consent else None
        record.dva_consent_version = DVA_CONSENT_VERSION if dva_consent else None
        return True

    async def ensure_auth_identity(
        self, record: AccountProvisioning, password: str
    ) -> AccountProvisioning:
        if record.auth_user_id:
            return record
        provisioning_id = record.provisioning_id
        try:
            record.auth_user_id = await self._create_or_recover_auth_identity(
                record, password
            )
            record.status = provisioningstat.auth_user_created
            record.last_error = None
            await self.session.commit()
            return record
        except SupabaseAuthRejectedError:
            await self.session.rollback()
            await self.record_provisioning_error(
                provisioning_id, "auth_identity_rejected"
            )
            raise
        except Exception:
            await self.session.rollback()
            await self.record_provisioning_error(
                provisioning_id, "auth_identity_creation_or_lookup_failed"
            )
            raise

    async def _create_or_recover_auth_identity(
        self, record: AccountProvisioning, password: str
    ) -> str:
        try:
            return await create_auth_user(
                email=record.email,
                password=password,
                metadata=self._auth_user_metadata(record),
            )
        except (SupabaseAuthError, httpx.HTTPError):
            auth_user = await find_auth_user_by_provisioning_id(
                record.provisioning_id
            )
            if auth_user is None:
                raise
            self.validate_auth_identity(record, auth_user)
            return auth_user["id"]

    @staticmethod
    def _auth_user_metadata(record: AccountProvisioning) -> dict:
        return {
            "matric_number": record.matric_number,
            "role": record.role.value,
            "campuspay_provisioning_id": record.provisioning_id,
        }

    @staticmethod
    def validate_auth_identity(record: AccountProvisioning, auth_user: dict) -> None:
        metadata = auth_user.get("user_metadata") or {}
        email = (auth_user.get("email") or "").strip().lower()
        if (
            email != record.email
            or metadata.get("campuspay_provisioning_id") != record.provisioning_id
            or metadata.get("matric_number") != record.matric_number
        ):
            raise ValueError("The Supabase identity does not match this provisioning record.")

    async def record_provisioning_error(
        self, provisioning_id: str, error_code: str
    ) -> None:
        record = await self.provisioning_repository.get_by_id(
            provisioning_id, for_update=True
        )
        if record is None or record.status == provisioningstat.completed:
            return
        record.attempts += 1
        record.last_error = error_code
        await self.session.commit()

    async def complete_profile(self, record: AccountProvisioning) -> users:
        if record.status == provisioningstat.completed:
            return await self._load_completed_profile(record)
        if not record.auth_user_id:
            raise RuntimeError("Supabase identity must exist before profile completion.")

        _, roster_entry, existing_user = await self._load_provisioning_profile(record)
        await self._claim_provisioning_roster(record, roster_entry, existing_user)
        user = existing_user or await self._create_provisioned_profile(record)
        await self._finish_provisioning(record)
        return user

    async def _load_completed_profile(self, record: AccountProvisioning) -> users:
        user = await self.user_repository.get_user_by_id(record.auth_user_id)
        if user is None:
            raise RuntimeError("Completed provisioning is missing its user profile.")
        return user

    async def _load_provisioning_profile(
        self, record: AccountProvisioning
    ) -> tuple[departments, rosters | None, users | None]:
        department = await self.roster_repository.get_department_by_id(
            record.department_id
        )
        if department is None:
            raise ValueError("Provisioning department does not exist.")
        roster_entry = await self.roster_repository.get_roster_entry(
            record.department_id, record.matric_number, for_update=True
        )
        existing_user = await self.user_repository.get_user_by_matric_number(
            record.matric_number
        )
        self._validate_existing_profile(record, existing_user)
        return department, roster_entry, existing_user

    @staticmethod
    def _validate_existing_profile(
        record: AccountProvisioning, user: users | None
    ) -> None:
        if user is None:
            return
        matches = (
            user.user_id == record.auth_user_id
            and user.email == record.email
            and user.role == record.role
            and user.department_id == record.department_id
        )
        if not matches:
            raise ValueError("Existing CampusPay profile does not match provisioning data.")

    async def _claim_provisioning_roster(
        self,
        record: AccountProvisioning,
        roster_entry: rosters | None,
        existing_user: users | None,
    ) -> None:
        if record.role == approles.Student:
            self._validate_student_roster(roster_entry, existing_user)
        elif roster_entry is None:
            await self.roster_repository.add_roster_entry(
                rosters(
                    department_id=record.department_id,
                    matric_number=record.matric_number,
                    full_name=record.full_name,
                    is_claimed=True,
                )
            )
        else:
            roster_entry.is_claimed = True

    @staticmethod
    def _validate_student_roster(
        roster_entry: rosters | None, existing_user: users | None
    ) -> None:
        if roster_entry is None:
            raise ValueError("Student is missing from the department roster.")
        if roster_entry.is_claimed and existing_user is None:
            raise ValueError("Student roster entry was claimed by another account.")

    async def _create_provisioned_profile(self, record: AccountProvisioning) -> users:
        if await self.user_repository.get_user_by_email(record.email):
            raise ValueError("A user with that email already exists.")
        if record.phone and await self.user_repository.get_user_by_phone(record.phone):
            raise ValueError("A user with that phone number already exists.")
        user = users(
            user_id=record.auth_user_id,
            matric_number=record.matric_number,
            department_id=record.department_id,
            role=record.role,
            full_name=record.full_name,
            email=record.email,
            phone=record.phone,
        )
        self.user_repository.add_user(user)
        return user

    async def _finish_provisioning(self, record: AccountProvisioning) -> None:
        if not await self.wallet_repository.get_wallet_exists(record.auth_user_id):
            self.wallet_repository.add_wallet(record.auth_user_id)
        record.status = provisioningstat.completed
        record.last_error = None
        record.completed_at = datetime.now(timezone.utc)
        await self.session.commit()
