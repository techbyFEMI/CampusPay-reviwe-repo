import pytest
from pydantic import ValidationError

from app.schemas.auth import ClaimAccountRequest, RepBootstrapRequest


def test_claim_contract_requires_phone_and_dva_consent():
    payload = ClaimAccountRequest(
        matric_number="DS123456",
        department_code="DS-101",
        email="student@example.edu",
        password="a-strong-password",
        phone=" +234 801 234 5678 ",
        dva_consent=True,
    )

    assert payload.phone == "+2348012345678"
    assert payload.dva_consent is True


def test_claim_contract_rejects_missing_phone_or_consent():
    values = {
        "matric_number": "DS123456",
        "department_code": "DS-101",
        "email": "student@example.edu",
        "password": "a-strong-password",
    }

    with pytest.raises(ValidationError):
        ClaimAccountRequest(**values, dva_consent=True)
    with pytest.raises(ValidationError):
        ClaimAccountRequest(**values, phone="+2348012345678")


def test_claim_contract_rejects_non_international_phone():
    with pytest.raises(ValidationError, match="E.164"):
        ClaimAccountRequest(
            matric_number="DS123456",
            department_code="DS-101",
            email="student@example.edu",
            password="a-strong-password",
            phone="08012345678",
            dva_consent=True,
        )


def test_rep_bootstrap_contract_requires_phone_without_dva_consent():
    payload = RepBootstrapRequest(
        matric_number="DSREP001",
        full_name="Sanusi Ibrahim",
        email="rep@example.edu",
        password="a-strong-password",
        phone="+2348012345678",
        department_name="Data Science",
    )

    assert payload.phone == "+2348012345678"
    assert not hasattr(payload, "dva_consent")
