"""Department roster lookup and maintenance use cases."""

import hashlib
import json

from sqlalchemy import select

from app.models.enums import approles
from app.models.identity import departments, rosters, users
from app.models.provisioning import AccountProvisioning
from app.repositories.roster import RosterRepository
from app.repositories.user import UserRepository
from app.services.errors import AccessDeniedError, UserNotFoundError

class RosterService:
    def __init__(
        self,
        session,
        roster_repository: RosterRepository,
        user_repository: UserRepository,
    ):
        self.session = session
        self.roster_repository = roster_repository
        self.user_repository = user_repository

    async def list_departments(self) -> tuple[list[dict], str]:
        departments_in_db = await self.roster_repository.list_departments()
        sessions = {
            row.session_id: row
            for row in await self.roster_repository.list_department_sessions(active_only=True)
        }
        data = [
            {
                "department_id": department.department_id,
                "name": department.name,
                "code": department.code,
                "session_id": department.session_id,
                "session_name": (
                    sessions[department.session_id].name
                    if department.session_id in sessions else None
                ),
            }
            for department in departments_in_db
            if department.session_id in sessions
        ]
        etag = hashlib.md5(
            json.dumps(data, sort_keys=True).encode("utf-8")
        ).hexdigest()
        return data, etag

    async def upload_department_roster(
        self, user_id: str, department_code: str, roster_data: list[dict]
    ) -> dict:
        department = await self._resolve_roster_upload_department(
            user_id, department_code
        )
        added, updated = await self._upsert_roster_rows(department, roster_data)
        await self.session.commit()
        return {
            "department_code": department.code,
            "department_name": department.name,
            "added": added,
            "updated": updated,
            "total_records": added + updated,
        }

    async def list_department_roster(
        self, user_id: str, department_code: str, *, limit: int, offset: int
    ) -> dict:
        department = await self._resolve_roster_upload_department(
            user_id, department_code
        )
        entries, total = await self.roster_repository.list_roster_entries(
            department.department_id, limit=limit, offset=offset
        )
        return {
            "department_code": department.code,
            "department_name": department.name,
            "total": total,
            "items": [self._roster_entry_response(entry) for entry in entries],
        }

    async def update_roster_entry(
        self,
        user_id: str,
        roster_id: str,
        department_code: str,
        matric_number: str,
        full_name: str,
    ) -> dict:
        department = await self._resolve_roster_upload_department(
            user_id, department_code
        )
        entry = await self.roster_repository.get_roster_entry_by_id(
            roster_id, for_update=True
        )
        if entry is None or entry.department_id != department.department_id:
            raise UserNotFoundError("Roster entry not found")

        matric = matric_number.strip().upper()
        name = " ".join(full_name.split())
        if not matric or not name:
            raise ValueError("Student ID or matric number and name are required.")

        duplicate = await self.roster_repository.get_roster_entry(
            department.department_id, matric
        )
        if duplicate is not None and duplicate.roster_id != entry.roster_id:
            raise ValueError("That student ID already exists in this department roster.")

        student = None
        if entry.is_claimed:
            student_result = await self.session.execute(
                select(users)
                .where(
                    users.department_id == department.department_id,
                    users.matric_number == entry.matric_number,
                    users.role == approles.Student,
                )
                .with_for_update()
            )
            student = student_result.scalar_one_or_none()
            if student is None:
                raise ValueError(
                    "This roster row is marked claimed but its student profile could not be found. Contact support before changing it."
                )

        provisioning_result = await self.session.execute(
            select(AccountProvisioning)
            .where(
                AccountProvisioning.department_id == department.department_id,
                AccountProvisioning.matric_number == entry.matric_number,
            )
            .with_for_update()
        )
        provisioning = provisioning_result.scalar_one_or_none()
        if student is None and provisioning and provisioning.auth_user_id:
            linked_user = await self.user_repository.get_user_by_id(
                provisioning.auth_user_id, for_update=True
            )
            if (
                linked_user is None
                or linked_user.department_id != department.department_id
                or linked_user.role != approles.Student
            ):
                raise ValueError(
                    "This roster row is linked to an account that could not be verified. Contact support before changing it."
                )
            student = linked_user
        if student is not None and provisioning is not None and provisioning.auth_user_id not in (
            None,
            student.user_id,
        ):
            raise ValueError(
                "This roster row is linked to a different account setup. Contact support before changing it."
            )

        if matric != entry.matric_number:
            existing_student = await self.user_repository.get_user_by_matric_number(matric)
            if existing_student is not None and (
                student is None or existing_student.user_id != student.user_id
            ):
                raise ValueError("That student ID is already attached to another account.")

            conflicting_provisioning = await self.session.execute(
                select(AccountProvisioning).where(
                    AccountProvisioning.matric_number == matric
                )
            )
            target_provisioning = conflicting_provisioning.scalar_one_or_none()
            if (
                target_provisioning is not None
                and (
                    provisioning is None
                    or target_provisioning.provisioning_id != provisioning.provisioning_id
                )
            ):
                raise ValueError("That student ID is already reserved by another account setup.")

        if student is not None:
            student.matric_number = matric
            student.full_name = name

        if provisioning is not None:
            provisioning.matric_number = matric
            provisioning.full_name = name

        entry.matric_number = matric
        entry.full_name = name
        await self.session.commit()
        return self._roster_entry_response(entry)

    @staticmethod
    def _roster_entry_response(entry: rosters) -> dict:
        return {
            "roster_id": entry.roster_id,
            "matric_number": entry.matric_number,
            "full_name": entry.full_name,
            "is_claimed": entry.is_claimed,
        }

    async def _resolve_roster_upload_department(
        self, user_id: str, department_code: str
    ) -> departments:
        user = await self.user_repository.get_user_by_id(user_id)
        if user is None:
            raise UserNotFoundError("User not found")
        if user.role not in (approles.Rep, approles.Admin):
            raise AccessDeniedError("Only department representatives or admins can upload rosters.")
        code = department_code.strip().upper()
        if user.role == approles.Rep:
            department = await self.roster_repository.get_department_by_id(user.department_id)
            if department is not None and department.code != code:
                department = None
        else:
            department = await self.roster_repository.get_department_by_code(code)
        if department is None:
            raise ValueError(f"Department code '{code}' not found or is ambiguous. Select the department session.")
        if user.role == approles.Rep and user.department_id != department.department_id:
            raise AccessDeniedError(
                "Representatives can only upload rosters for their assigned department."
            )
        return department

    async def _upsert_roster_rows(
        self, department: departments, roster_data: list[dict]
    ) -> tuple[int, int]:
        added = 0
        updated = 0
        for row in roster_data:
            matric = row["matric_number"].strip().upper()
            full_name = row["full_name"].strip()
            entry = await self.roster_repository.get_roster_entry(
                department.department_id, matric
            )
            if entry is None:
                await self.roster_repository.add_roster_entry(
                    rosters(
                        department_id=department.department_id,
                        matric_number=matric,
                        full_name=full_name,
                        is_claimed=False,
                    )
                )
                added += 1
            else:
                entry.full_name = full_name
                updated += 1
        return added, updated

    async def lookup_matric_number(
        self, matric_number: str, department_code: str | None,
        department_id: str | None = None,
    ) -> dict:
        department, matric = await self._resolve_matric_department(
            matric_number, department_code, department_id
        )
        entry = await self.roster_repository.get_roster_entry(
            department.department_id, matric
        )
        academic_session = (
            await self.roster_repository.get_department_session(department.session_id)
            if department.session_id else None
        )
        if entry is None:
            return {
                "found": False,
                "message": "Matriculation number not found in class roster for this department.",
            }
        return {
            "found": True,
            "matric_number": matric,
            "full_name": entry.full_name,
            "is_claimed": entry.is_claimed,
            "department_name": department.name,
            "department_code": department.code,
            "department_id": department.department_id,
            "session_id": department.session_id,
            "session_name": academic_session.name if academic_session else None,
        }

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
