from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from app.models.enums import approles
from app.schemas.admin import DepartmentSessionCreate, RepInvitationComplete
from app.services.auth.rep_bootstrap_service import RepBootstrapService
from app.services.auth.roster_service import RosterService
from app.services.auth.student_claim_service import StudentClaimService


def make_roster_service():
    session = AsyncMock()
    roster_repository = MagicMock()
    user_repository = MagicMock()
    return (
        RosterService(session, roster_repository, user_repository),
        roster_repository,
    )


@pytest.mark.asyncio
async def test_public_department_list_includes_only_assigned_active_sessions():
    service, repository = make_roster_service()
    active = SimpleNamespace(session_id="session-29", name="Class 29")
    repository.list_departments = AsyncMock(return_value=[
        SimpleNamespace(department_id="dept-active", name="Data Science", code="DS", session_id="session-29"),
        SimpleNamespace(department_id="dept-unassigned", name="Data Science", code="DS", session_id=None),
        SimpleNamespace(department_id="dept-inactive", name="Data Science", code="DS", session_id="session-old"),
    ])
    repository.list_department_sessions = AsyncMock(return_value=[active])

    rows, etag = await service.list_departments()

    assert rows == [{
        "department_id": "dept-active",
        "name": "Data Science",
        "code": "DS",
        "session_id": "session-29",
        "session_name": "Class 29",
    }]
    assert etag
    repository.list_department_sessions.assert_awaited_once_with(active_only=True)


@pytest.mark.asyncio
async def test_matric_lookup_requires_matching_active_department_session():
    service, repository = make_roster_service()
    department = SimpleNamespace(
        department_id="department-29", name="Data Science", code="DS", session_id="session-29"
    )
    academic_session = SimpleNamespace(name="Class 29", is_active=True)
    entry = SimpleNamespace(full_name="Ada Student", is_claimed=False)
    repository.get_department_by_id = AsyncMock(return_value=department)
    repository.get_department_session = AsyncMock(return_value=academic_session)
    repository.get_roster_entry = AsyncMock(return_value=entry)

    result = await service.lookup_matric_number(
        " ds123 ", "ds", department_id="department-29"
    )

    assert result == {
        "found": True,
        "matric_number": "DS123",
        "full_name": "Ada Student",
        "is_claimed": False,
        "department_name": "Data Science",
        "department_code": "DS",
        "department_id": "department-29",
        "session_id": "session-29",
        "session_name": "Class 29",
    }
    repository.get_roster_entry.assert_awaited_once_with("department-29", "DS123")

    with pytest.raises(ValueError, match="does not exist"):
        await service._resolve_matric_department("DS123", "OTHER", "department-29")


@pytest.mark.asyncio
async def test_matric_lookup_rejects_inactive_or_unassigned_department():
    service, repository = make_roster_service()
    department = SimpleNamespace(
        department_id="department-old", code="DS", session_id="session-old"
    )
    repository.get_department_by_id = AsyncMock(return_value=department)
    repository.get_department_session = AsyncMock(
        return_value=SimpleNamespace(name="Old Class", is_active=False)
    )

    with pytest.raises(ValueError, match="does not exist"):
        await service._resolve_matric_department("DS123", "DS", "department-old")
    repository.get_roster_entry = AsyncMock()
    repository.get_roster_entry.assert_not_awaited()

    department.session_id = None
    with pytest.raises(ValueError, match="does not exist"):
        await service._resolve_matric_department("DS123", "DS", "department-old")


@pytest.mark.asyncio
async def test_student_claim_resolves_department_by_id_and_checks_active_session():
    provisioning = MagicMock()
    provisioning.roster_repository = MagicMock()
    provisioning.provisioning_repository = MagicMock()
    dva_service = MagicMock()
    service = StudentClaimService(provisioning, dva_service)
    department = SimpleNamespace(
        department_id="department-29", code="DS", session_id="session-29"
    )
    provisioning.roster_repository.get_department_by_id = AsyncMock(return_value=department)
    provisioning.roster_repository.get_department_session = AsyncMock(
        return_value=SimpleNamespace(is_active=True)
    )

    resolved, matric = await service._resolve_matric_department(
        " ds123 ", "DS", "department-29"
    )

    assert resolved is department
    assert matric == "DS123"

    provisioning.roster_repository.get_department_session.return_value = SimpleNamespace(
        is_active=False
    )
    with pytest.raises(ValueError, match="does not exist"):
        await service._resolve_matric_department("DS123", "DS", "department-29")


def test_department_session_and_rep_onboarding_contracts_normalize_and_require_selection():
    session = DepartmentSessionCreate(name="  cLaSs 29  ")
    assert session.name == "Class 29"

    required = {
        "token": "x" * 32,
        "matric_number": "DSREP001",
        "full_name": "Ada Rep",
        "password": "a-strong-password",
        "transaction_pin": "1234",
        "phone": "+2348012345678",
        "department_name": "Data Science",
        "department_code": " ds ",
    }
    with pytest.raises(ValidationError):
        RepInvitationComplete(**required)

    payload = RepInvitationComplete(**required, session_id="session-29")
    assert payload.department_code == "DS"
    assert payload.session_id == "session-29"


@pytest.mark.asyncio
async def test_rep_cannot_upload_when_department_code_does_not_match_assigned_department():
    service, repository = make_roster_service()
    user = SimpleNamespace(role=approles.Rep, department_id="department-29")
    department = SimpleNamespace(department_id="department-29", code="DS")
    service.user_repository.get_user_by_id = AsyncMock(return_value=user)
    repository.get_department_by_id = AsyncMock(return_value=department)

    with pytest.raises(ValueError, match="not found or is ambiguous"):
        await service._resolve_roster_upload_department("rep-1", "OTHER")
    repository.get_department_by_id.assert_awaited_once_with("department-29")


@pytest.mark.asyncio
async def test_rep_bootstrap_scopes_same_department_code_to_selected_session():
    account_service = MagicMock()
    account_service.roster_repository = MagicMock()
    account_service.provisioning_repository = MagicMock()
    service = RepBootstrapService(account_service)
    account_service.roster_repository.add_department = AsyncMock()
    account_service.roster_repository.get_department_session = AsyncMock(
        return_value=SimpleNamespace(is_active=True)
    )
    account_service.roster_repository.get_department_by_code = AsyncMock(return_value=None)
    created_department = SimpleNamespace(
        department_id="department-30", name="Data Science", code="DS", session_id="session-30"
    )
    account_service.roster_repository.add_department = AsyncMock(
        return_value=created_department
    )

    department = await service._bootstrap_department(
        "Data Science", "ds", "session-30", existing=None
    )

    assert department is created_department
    account_service.roster_repository.get_department_by_code.assert_awaited_once_with(
        "DS", "session-30"
    )
    added_department = account_service.roster_repository.add_department.await_args.args[0]
    assert added_department.code == "DS"
    assert added_department.session_id == "session-30"


@pytest.mark.asyncio
async def test_rep_bootstrap_rejects_missing_or_inactive_session_before_department_creation():
    account_service = MagicMock()
    account_service.roster_repository = MagicMock()
    account_service.provisioning_repository = MagicMock()
    service = RepBootstrapService(account_service)
    account_service.roster_repository.add_department = AsyncMock()
    account_service.roster_repository.get_department_session = AsyncMock(
        return_value=SimpleNamespace(is_active=False)
    )

    with pytest.raises(ValueError, match="select your class/session"):
        await service._bootstrap_department("Data Science", "DS", None, existing=None)
    with pytest.raises(ValueError, match="not available"):
        await service._bootstrap_department("Data Science", "DS", "session-old", existing=None)
    account_service.roster_repository.add_department.assert_not_awaited()


@pytest.mark.asyncio
async def test_incomplete_rep_setup_cannot_switch_class_session():
    account_service = MagicMock()
    account_service.roster_repository = MagicMock()
    account_service.provisioning_repository = MagicMock()
    service = RepBootstrapService(account_service)
    account_service.roster_repository.add_department = AsyncMock()
    account_service.roster_repository.get_department_session = AsyncMock(
        return_value=SimpleNamespace(is_active=True)
    )
    account_service.roster_repository.get_department_by_id = AsyncMock(
        return_value=SimpleNamespace(
            department_id="department-29", code="DS", session_id="session-29"
        )
    )
    existing = SimpleNamespace(role=approles.Rep, department_id="department-29")

    with pytest.raises(ValueError, match="another class/session"):
        await service._bootstrap_department("Data Science", "DS", "session-30", existing)
    account_service.roster_repository.add_department.assert_not_awaited()
