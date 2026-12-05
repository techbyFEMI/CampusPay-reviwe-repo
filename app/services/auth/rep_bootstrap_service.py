"""Bootstrap a department representative account."""

import random
import re
import asyncio

import bcrypt

from app.models.enums import approles
from app.models.identity import departments, users
from app.models.provisioning import AccountProvisioning
from app.services.auth.account_provisioning_service import AccountProvisioningService
from app.services.supabase_auth import sign_in


class RepBootstrapService:
    def __init__(
        self,
        account_provisioning_service: AccountProvisioningService,
    ) -> None:
        self.account_provisioning_service = account_provisioning_service
        self.roster_repository = account_provisioning_service.roster_repository
        self.provisioning_repository = (
            account_provisioning_service.provisioning_repository
        )

    async def bootstrap_rep(
        self,
        *,
        matric_number: str,
        full_name: str,
        email: str,
        password: str,
        transaction_pin: str,
        phone: str,
        department_name: str,
        department_code: str | None = None,
        session_id: str | None = None,
    ) -> dict:
        matric = matric_number.strip().upper()
        name = full_name.strip()
        clean_email = email.strip().lower()
        clean_phone = phone.strip()
        department, record = await self._prepare_rep_provisioning(
            matric,
            name,
            clean_email,
            clean_phone,
            department_name.strip(),
            department_code,
            session_id,
        )
        record = await self.account_provisioning_service.ensure_auth_identity(
            record, password
        )
        rep = await self.account_provisioning_service.complete_profile(record)
        rep.transaction_pin_hash = (
            await asyncio.to_thread(
                bcrypt.hashpw, transaction_pin.encode(), bcrypt.gensalt()
            )
        ).decode()
        await self.account_provisioning_service.session.commit()
        session = await sign_in(email=clean_email, password=password)
        return self._rep_response(session, rep, department)

    async def _prepare_rep_provisioning(
        self,
        matric: str,
        name: str,
        email: str,
        phone: str,
        department_name: str,
        department_code: str | None,
        session_id: str | None,
    ) -> tuple[departments, AccountProvisioning]:
        existing = await self.provisioning_repository.get_by_matric(matric)
        department = await self._bootstrap_department(
            department_name, department_code, session_id, existing
        )
        record = await self.account_provisioning_service.reserve_account(
            matric_number=matric,
            full_name=name,
            email=email,
            phone=phone,
            dva_consent=False,
            role=approles.Rep,
            department=department,
        )
        return department, record

    async def _bootstrap_department(
        self,
        department_name: str,
        department_code: str | None,
        session_id: str | None,
        existing: AccountProvisioning | None,
    ) -> departments:
        if not session_id:
            raise ValueError("Please select your class/session.")
        academic_session = await self.roster_repository.get_department_session(session_id)
        if academic_session is None or not academic_session.is_active:
            raise ValueError("That class/session is not available. Please select another one.")
        if existing is not None:
            if existing.role != approles.Rep:
                raise ValueError("This matriculation number is already claimed by a student.")
            department = await self.roster_repository.get_department_by_id(
                existing.department_id
            )
            if department is None:
                raise ValueError("The department for this incomplete setup no longer exists.")
            if department_code and department.code != department_code.strip().upper():
                raise ValueError("This matriculation number is provisioned for another department.")
            if department.session_id != session_id:
                raise ValueError("This matriculation number is already provisioned for another class/session.")
            return department

        code = department_code.strip().upper() if department_code else None
        department = (
            await self.roster_repository.get_department_by_code(code, session_id) if code else None
        )
        if department is not None:
            return department
        code = code or await self._generate_department_code(department_name, session_id)
        return await self.roster_repository.add_department(
            departments(name=department_name, code=code, session_id=session_id)
        )

    @staticmethod
    def _rep_response(session: dict, rep: users, department: departments) -> dict:
        return {
            **session,
            "user_id": rep.user_id,
            "role": approles.Rep.value,
            "full_name": rep.full_name,
            "department_name": department.name,
            "department_code": department.code,
            "department_session_id": department.session_id,
        }

    async def _generate_department_code(self, department_name: str, session_id: str) -> str:
        words = re.findall(r"[A-Za-z0-9]+", department_name)
        if not words:
            prefix = "DEPT"
        elif len(words) == 1:
            prefix = words[0][:4].upper()
        else:
            prefix = "".join(word[0].upper() for word in words[:4])
        while True:
            code = f"{prefix}-{random.randint(100, 999)}"
            if await self.roster_repository.get_department_by_code(code, session_id) is None:
                return code
