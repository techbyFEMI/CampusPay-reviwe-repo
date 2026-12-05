"""Translate CampusPay's roster name into Paystack's customer fields."""


def split_paystack_name(full_name: str) -> tuple[str, str | None, str]:
    """Split ``first [middle ...] last`` into Paystack's name fields."""
    parts = full_name.split()
    if len(parts) < 2:
        raise ValueError("A Paystack DVA requires at least a first and last name.")
    middle_name = " ".join(parts[1:-1]) or None
    return parts[0], middle_name, parts[-1]


def build_dva_assignment_payload(
    *,
    full_name: str,
    email: str,
    phone: str,
    preferred_bank: str,
) -> dict[str, str]:
    """Build the customer fields accepted by Paystack's DVA assign endpoint.

    CampusPay's roster currently supplies one display name. We follow the
    roster convention ``first [middle ...] last``: the first token is the
    first name, the final token is the last name, and any interior tokens form
    the optional middle name.
    """
    first_name, middle_name, last_name = split_paystack_name(full_name)
    if not email.strip() or not phone.strip():
        raise ValueError("A Paystack DVA requires the customer's email and phone.")
    if not preferred_bank.strip():
        raise ValueError("A Paystack preferred bank is required.")

    payload = {
        "email": email.strip().lower(),
        "first_name": first_name,
        "last_name": last_name,
        "phone": phone.strip(),
        "preferred_bank": preferred_bank.strip(),
        "country": "NG",
    }
    if middle_name:
        payload["middle_name"] = middle_name
    return payload
