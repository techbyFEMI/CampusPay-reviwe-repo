"""Claim a student account from a department roster."""

from app.models.enums import approles
from app.models.identity import departments, rosters
from app.services.auth.account_provisioning_service import AccountProvisioningService
from app.services.dva_provisioning_service import DVAProvisioningService
from app.services.supabase_auth import sign_in


class StudentClaimService:
    def __init__(
        self,
        account_provisioning_service: AccountProvisioningService,
        dva_provisioning_service: DVAProvisioningService,
    ) -> None:
        self.account_provisioning_service = account_provisioning_service
        self.dva_provisioning_service = dva_provisioning_service
        self.provisioning_repository = (
            account_provisioning_service.provisioning_repository
        )
        self.roster_repository = account_provisioning_service.roster_repository

    async def claim_student_account(
        self,
        *,
        matric_number: str,
        department_code: str | None,
        department_id: str | None = None,
        email: str,
        password: str,
        phone: str | None = None,
        dva_consent: bool = False,
    ) -> dict:
        department, roster_entry, matric = await self._load_student_claim(
            matric_number, department_code, department_id
        )
        clean_email = email.strip().lower()
        clean_phone = phone.strip() if phone else None
        if not clean_phone:
            raise ValueError("A phone number is required to create a Paystack DVA.")
        if not dva_consent:
            raise ValueError("Consent is required to create a Paystack DVA.")
        record = await self.account_provisioning_service.reserve_account(
            matric_number=matric,
            full_name=roster_entry.full_name,
            email=clean_email,
            phone=clean_phone,
            dva_consent=dva_consent,
            role=approles.Student,
            department=department,
        )
        record = await self.account_provisioning_service.ensure_auth_identity(
            record, password
        )
        student = await self.account_provisioning_service.complete_profile(record)
        dva = await self.dva_provisioning_service.ensure_for_user(student, record)
        session = await sign_in(email=clean_email, password=password)
        return {
            **session,
            "user_id": student.user_id,
            "role": approles.Student.value,
            "full_name": student.full_name,
            "matric_number": matric,
            "balance_kobo": 0,
            "dva_status": dva.dva_status.value,
            "bank_account_number": dva.bank_account_number,
            "bank_name": dva.bank_name,
        }

    async def _load_student_claim(
        self, matric_number: str, department_code: str | None,
        department_id: str | None = None,
    ) -> tuple[departments, rosters, str]:
        department, matric = await self._resolve_matric_department(
            matric_number, department_code, department_id
        )
        existing = await self.provisioning_repository.get_by_matric(matric)
        if existing and (
            existing.role != approles.Student
            or existing.department_id != department.department_id
        ):
            raise ValueError("This matriculation number is provisioned for another account.")
        roster_entry = await self.roster_repository.get_roster_entry(
            department.department_id, matric, for_update=True
        )
        if roster_entry is None:
            raise ValueError(
                "Matriculation number not found in official department roster. Access denied."
            )
        if roster_entry.is_claimed and existing is None:
            raise ValueError("This matriculation number has already been claimed. Please log in.")
        return department, roster_entry, matric

    async def _resolve_matric_department(
        self, matric_number: str, department_code: str | None,
        department_id: str | None = None,
    ) -> tuple[departments, str]:
        department = None
        if department_id:
            department = await self.roster_repository.get_department_by_id(department_id)
            if department and department_code and department.code != department_code.strip().upper():
                department = None
        elif department_code:
            code = department_code.strip().upper()
            department = await self.roster_repository.get_department_by_code(code)
        if department and department.session_id:
            session = await self.roster_repository.get_department_session(department.session_id)
            if session is None or not session.is_active:
                department = None
        else:
            department = None
        if department is None:
            raise ValueError("Department or class/session does not exist. Please select it again.")
        return department, matric_number.strip().upper()
