from unittest.mock import AsyncMock, MagicMock
from types import SimpleNamespace

import pytest

from app.models.enums import approles
from app.services.auth.roster_service import RosterService
from app.services.errors import AccessDeniedError


@pytest.mark.asyncio
async def test_roster_upload_uses_database_role():
    session = AsyncMock()
    roster_repository = MagicMock()
    user_repository = MagicMock()
    student = MagicMock(role=approles.Student)
    user_repository.get_user_by_id = AsyncMock(return_value=student)
    service = RosterService(session, roster_repository, user_repository)

    with pytest.raises(AccessDeniedError):
        await service.upload_department_roster(
            user_id="student-id",
            department_code="DS",
            roster_data=[],
        )


@pytest.mark.asyncio
async def test_rep_can_upload_roster_for_existing_department():
    session = AsyncMock()
    roster_repository = MagicMock()
    user_repository = MagicMock()
    rep = MagicMock(role=approles.Rep, department_id="department-1")
    department = MagicMock(department_id="department-1")
    department.name = "Data Science"
    department.code = "DS"
    user_repository.get_user_by_id = AsyncMock(return_value=rep)
    roster_repository.get_department_by_id = AsyncMock(return_value=department)
    service = RosterService(session, roster_repository, user_repository)

    result = await service.upload_department_roster(
        user_id="rep-id",
        department_code=" ds ",
        roster_data=[],
    )

    assert result == {
        "department_code": "DS",
        "department_name": "Data Science",
        "added": 0,
        "updated": 0,
        "total_records": 0,
    }
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_rep_roster_upload_accepts_alphanumeric_provisional_student_id():
    session = AsyncMock()
    roster_repository = MagicMock()
    user_repository = MagicMock()
    rep = SimpleNamespace(role=approles.Rep, department_id="department-1")
    department = SimpleNamespace(
        department_id="department-1", name="Data Science", code="DTS"
    )
    added_entries = []
    user_repository.get_user_by_id = AsyncMock(return_value=rep)
    roster_repository.get_department_by_id = AsyncMock(return_value=department)
    roster_repository.get_roster_entry = AsyncMock(return_value=None)
    roster_repository.add_roster_entry = AsyncMock(
        side_effect=lambda entry: added_entries.append(entry)
    )
    service = RosterService(session, roster_repository, user_repository)

    result = await service.upload_department_roster(
        user_id="rep-id",
        department_code="DTS",
        roster_data=[
            {
                "matric_number": "202550666789CF",
                "full_name": "Test Matric Student",
            }
        ],
    )

    assert result["added"] == 1
    assert added_entries[0].matric_number == "202550666789CF"
    assert added_entries[0].full_name == "Test Matric Student"
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_rep_cannot_upload_roster_for_another_department():
    session = AsyncMock()
    roster_repository = MagicMock()
    user_repository = MagicMock()
    rep = MagicMock(role=approles.Rep, department_id="rep-dept")
    other_department = MagicMock(department_id="other-dept")
    user_repository.get_user_by_id = AsyncMock(return_value=rep)
    roster_repository.get_department_by_id = AsyncMock(return_value=other_department)
    service = RosterService(session, roster_repository, user_repository)

    with pytest.raises(ValueError, match="not found or is ambiguous"):
        await service.upload_department_roster(
            user_id="rep-id",
            department_code="OTHER",
            roster_data=[],
        )

    session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_rep_can_replace_provisional_id_on_unclaimed_roster_row():
    session = AsyncMock()
    session.execute.return_value = MagicMock(scalar_one_or_none=MagicMock(return_value=None))
    roster_repository = MagicMock()
    user_repository = MagicMock()
    rep = SimpleNamespace(role=approles.Rep, department_id="department-1")
    department = SimpleNamespace(
        department_id="department-1", code="DTS", name="Data Science"
    )
    entry = SimpleNamespace(
        roster_id="roster-1",
        department_id="department-1",
        matric_number="202550666789CF",
        full_name="Test Student",
        is_claimed=False,
    )
    user_repository.get_user_by_id = AsyncMock(return_value=rep)
    user_repository.get_user_by_matric_number = AsyncMock(return_value=None)
    roster_repository.get_department_by_id = AsyncMock(return_value=department)
    roster_repository.get_roster_entry_by_id = AsyncMock(return_value=entry)
    roster_repository.get_roster_entry = AsyncMock(return_value=None)
    service = RosterService(session, roster_repository, user_repository)

    result = await service.update_roster_entry(
        user_id="rep-1",
        roster_id="roster-1",
        department_code="dts",
        matric_number="DTS/25/9922",
        full_name="  Test   Student Updated ",
    )

    assert entry.matric_number == "DTS/25/9922"
    assert entry.full_name == "Test Student Updated"
    assert result["is_claimed"] is False
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_rep_id_change_keeps_claimed_student_identity_and_updates_provisioning():
    student = SimpleNamespace(
        user_id="student-1",
        department_id="department-1",
        matric_number="202550666789CF",
        full_name="Direct Entry Student",
        role=approles.Student,
    )
    provisioning = SimpleNamespace(
        auth_user_id="student-1", matric_number="202550666789CF"
    )

    class Result:
        def __init__(self, value):
            self.value = value

        def scalar_one_or_none(self):
            return self.value

    session = AsyncMock()
    session.execute = AsyncMock(
        side_effect=[Result(student), Result(provisioning), Result(None)]
    )
    roster_repository = MagicMock()
    user_repository = MagicMock()
    rep = SimpleNamespace(role=approles.Rep, department_id="department-1")
    department = SimpleNamespace(
        department_id="department-1", code="DTS", name="Data Science"
    )
    entry = SimpleNamespace(
        roster_id="roster-1",
        department_id="department-1",
        matric_number="202550666789CF",
        full_name="Direct Entry Student",
        is_claimed=True,
    )
    user_repository.get_user_by_id = AsyncMock(return_value=rep)
    user_repository.get_user_by_matric_number = AsyncMock(return_value=None)
    roster_repository.get_department_by_id = AsyncMock(return_value=department)
    roster_repository.get_roster_entry_by_id = AsyncMock(return_value=entry)
    roster_repository.get_roster_entry = AsyncMock(return_value=None)
    service = RosterService(session, roster_repository, user_repository)

    await service.update_roster_entry(
        user_id="rep-1",
        roster_id="roster-1",
        department_code="DTS",
        matric_number="DTS/25/9922",
        full_name="Direct Entry Student Updated",
    )

    assert entry.matric_number == student.matric_number == provisioning.matric_number == "DTS/25/9922"
    assert entry.full_name == student.full_name == "Direct Entry Student Updated"
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_rep_id_change_updates_pending_account_provisioning_for_unclaimed_row():
    class Result:
        def __init__(self, value):
            self.value = value

        def scalar_one_or_none(self):
            return self.value

    provisioning = SimpleNamespace(
        provisioning_id="provisioning-1",
        auth_user_id=None,
        matric_number="202550666789CF",
        full_name="Direct Entry Student",
    )
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=[Result(provisioning), Result(None)])
    roster_repository = MagicMock()
    user_repository = MagicMock()
    rep = SimpleNamespace(role=approles.Rep, department_id="department-1")
    department = SimpleNamespace(
        department_id="department-1", code="DTS", name="Data Science"
    )
    entry = SimpleNamespace(
        roster_id="roster-1",
        department_id="department-1",
        matric_number="202550666789CF",
        full_name="Direct Entry Student",
        is_claimed=False,
    )
    user_repository.get_user_by_id = AsyncMock(return_value=rep)
    user_repository.get_user_by_matric_number = AsyncMock(return_value=None)
    roster_repository.get_department_by_id = AsyncMock(return_value=department)
    roster_repository.get_roster_entry_by_id = AsyncMock(return_value=entry)
    roster_repository.get_roster_entry = AsyncMock(return_value=None)
    service = RosterService(session, roster_repository, user_repository)

    await service.update_roster_entry(
        user_id="rep-1",
        roster_id="roster-1",
        department_code="DTS",
        matric_number="DTS/25/9922",
        full_name="Direct Entry Student Updated",
    )

    assert entry.matric_number == provisioning.matric_number == "DTS/25/9922"
    assert entry.full_name == provisioning.full_name == "Direct Entry Student Updated"
    session.commit.assert_awaited_once()
