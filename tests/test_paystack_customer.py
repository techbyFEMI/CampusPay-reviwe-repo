import pytest

from app.services.paystack_customer import build_dva_assignment_payload


def test_dva_payload_maps_two_part_name_to_paystack_fields():
    payload = build_dva_assignment_payload(
        full_name="Sanusi Ibrahim",
        email="SANUSI@example.edu ",
        phone=" +2348012345678 ",
        preferred_bank="test-bank",
    )

    assert payload == {
        "email": "sanusi@example.edu",
        "first_name": "Sanusi",
        "last_name": "Ibrahim",
        "phone": "+2348012345678",
        "preferred_bank": "test-bank",
        "country": "NG",
    }


def test_dva_payload_maps_middle_name_without_losing_tokens():
    payload = build_dva_assignment_payload(
        full_name="Sanusi Abdul Rahman Ibrahim",
        email="student@example.edu",
        phone="+2348012345678",
        preferred_bank="test-bank",
    )

    assert payload["first_name"] == "Sanusi"
    assert payload["middle_name"] == "Abdul Rahman"
    assert payload["last_name"] == "Ibrahim"


@pytest.mark.parametrize(
    "full_name", ["Sanusi", "", "   "]
)
def test_dva_payload_rejects_name_without_first_and_last(full_name):
    with pytest.raises(ValueError, match="first and last name"):
        build_dva_assignment_payload(
            full_name=full_name,
            email="student@example.edu",
            phone="+2348012345678",
            preferred_bank="test-bank",
        )


def test_dva_payload_requires_phone():
    with pytest.raises(ValueError, match="email and phone"):
        build_dva_assignment_payload(
            full_name="Sanusi Ibrahim",
            email="student@example.edu",
            phone="  ",
            preferred_bank="test-bank",
        )
