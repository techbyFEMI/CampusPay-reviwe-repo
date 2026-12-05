"""Persistence operations for departments and their student rosters."""

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.identity import DepartmentSession, departments, rosters


class RosterRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def list_departments(self) -> list[departments]:
        result = await self.session.execute(
            select(departments).order_by(departments.name)
        )
        return list(result.scalars().all())

    async def list_department_sessions(self, *, active_only: bool = True) -> list[DepartmentSession]:
        statement = select(DepartmentSession)
        if active_only:
            statement = statement.where(DepartmentSession.is_active.is_(True))
        result = await self.session.execute(statement.order_by(DepartmentSession.name))
        return list(result.scalars().all())

    async def get_department_session(self, session_id: str) -> DepartmentSession | None:
        return await self.session.get(DepartmentSession, session_id)

    async def get_department_by_code(
        self, code: str, session_id: str | None = None
    ) -> departments | None:
        statement = select(departments).where(departments.code == code)
        if session_id is not None:
            statement = statement.where(departments.session_id == session_id)
        result = await self.session.execute(statement.order_by(departments.created_at))
        matches = list(result.scalars().all())
        return matches[0] if len(matches) == 1 else None

    async def get_department_by_id(self, department_id: str) -> departments | None:
        result = await self.session.execute(
            select(departments).where(departments.department_id == department_id)
        )
        return result.scalar_one_or_none()

    async def add_department(self, department: departments) -> departments:
        self.session.add(department)
        await self.session.flush()
        return department

    async def get_roster_entry(
        self,
        department_id: str,
        matric_number: str,
        *,
        for_update: bool = False,
    ) -> rosters | None:
        statement = select(rosters).where(
            rosters.department_id == department_id,
            rosters.matric_number == matric_number,
        )
        if for_update:
            statement = statement.with_for_update()
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def get_roster_entry_by_id(
        self, roster_id: str, *, for_update: bool = False
    ) -> rosters | None:
        statement = select(rosters).where(rosters.roster_id == roster_id)
        if for_update:
            statement = statement.with_for_update()
        result = await self.session.execute(statement)
        return result.scalar_one_or_none()

    async def list_roster_entries(
        self, department_id: str, *, limit: int, offset: int
    ) -> tuple[list[rosters], int]:
        rows = await self.session.execute(
            select(rosters)
            .where(rosters.department_id == department_id)
            .order_by(rosters.matric_number, rosters.roster_id)
            .limit(limit)
            .offset(offset)
        )
        total = await self.session.scalar(
            select(func.count()).select_from(rosters).where(
                rosters.department_id == department_id
            )
        )
        return list(rows.scalars().all()), int(total or 0)

    async def add_roster_entry(self, roster_entry: rosters) -> rosters:
        self.session.add(roster_entry)
        await self.session.flush()
        return roster_entry
