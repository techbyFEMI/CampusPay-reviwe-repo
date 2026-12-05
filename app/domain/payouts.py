"""Pure payout amount and cost calculations in integer kobo."""

from dataclasses import dataclass


MIN_TRANSFER_KOBO = 5_000
MAX_TRANSFER_KOBO = 1_000_000_000
# This table is the single source for Paystack's published NGN transfer-fee
# bands. Keep the quote search and the amount-to-fee lookup tied to it.
TRANSFER_FEE_BANDS = (
    (1_000, MIN_TRANSFER_KOBO, 500_000),
    (2_500, 500_001, 5_000_000),
    (5_000, 5_000_001, MAX_TRANSFER_KOBO),
)
STAMP_DUTY_THRESHOLD_KOBO = 1_000_000
STAMP_DUTY_KOBO = 5_000


class InvalidPayoutQuoteError(ValueError):
    """A payout amount or balance cannot produce a valid transfer quote."""


@dataclass(frozen=True, slots=True)
class PayoutQuote:
    principal_kobo: int
    transfer_fee_kobo: int
    stamp_duty_kobo: int
    total_debit_kobo: int
    remaining_balance_kobo: int


def quote_exact_amount(principal_kobo: int, available_kobo: int) -> PayoutQuote:
    """Quote a supplier amount; fees are added to the rep's required balance."""
    _validate_available_balance(available_kobo)
    _validate_principal(principal_kobo)
    transfer_fee, stamp_duty = _costs_for_principal(principal_kobo)
    total_debit = principal_kobo + transfer_fee + stamp_duty
    if total_debit > available_kobo:
        raise InvalidPayoutQuoteError(
            "Available rep proceeds do not cover the amount and payout costs."
        )
    return PayoutQuote(
        principal_kobo=principal_kobo,
        transfer_fee_kobo=transfer_fee,
        stamp_duty_kobo=stamp_duty,
        total_debit_kobo=total_debit,
        remaining_balance_kobo=available_kobo - total_debit,
    )


def quote_withdraw_all(available_kobo: int) -> PayoutQuote:
    """Maximize the supplier transfer while debiting only this rep's balance.

    Paystack's fixed fee bands have step changes. Enumerating each published
    fee and stamp-duty combination avoids oscillating around a band boundary.
    Any small remainder caused by those steps stays available to the rep.
    """
    _validate_available_balance(available_kobo)
    fee_bands = TRANSFER_FEE_BANDS
    candidates: list[PayoutQuote] = []
    for transfer_fee, band_minimum, band_maximum in fee_bands:
        for stamp_duty, duty_minimum, duty_maximum in (
            (0, 0, 999_999),
            (5_000, 1_000_000, MAX_TRANSFER_KOBO),
        ):
            principal = min(
                available_kobo - transfer_fee - stamp_duty,
                band_maximum,
                duty_maximum,
            )
            if principal < max(band_minimum, duty_minimum):
                continue
            actual_fee, actual_duty = _costs_for_principal(principal)
            if (actual_fee, actual_duty) != (transfer_fee, stamp_duty):
                continue
            total_debit = principal + transfer_fee + stamp_duty
            candidates.append(
                PayoutQuote(
                    principal_kobo=principal,
                    transfer_fee_kobo=transfer_fee,
                    stamp_duty_kobo=stamp_duty,
                    total_debit_kobo=total_debit,
                    remaining_balance_kobo=available_kobo - total_debit,
                )
            )
    if not candidates:
        raise InvalidPayoutQuoteError(
            "The available balance cannot fund a valid single transfer."
        )
    return max(candidates, key=lambda quote: quote.principal_kobo)


def _costs_for_principal(principal_kobo: int) -> tuple[int, int]:
    # Paystack Nigeria bank-transfer pricing: ₦10 up to ₦5,000, ₦25 up to
    # ₦50,000, then ₦50; the separate ₦50 stamp duty starts at ₦10,000.
    transfer_fee_kobo = next(
        fee for fee, minimum, maximum in TRANSFER_FEE_BANDS
        if minimum <= principal_kobo <= maximum
    )
    stamp_duty_kobo = (
        STAMP_DUTY_KOBO
        if principal_kobo >= STAMP_DUTY_THRESHOLD_KOBO
        else 0
    )
    return transfer_fee_kobo, stamp_duty_kobo


def _validate_available_balance(available_kobo: int) -> None:
    if type(available_kobo) is not int or available_kobo <= 0:
        raise InvalidPayoutQuoteError("Available balance must be positive integer kobo.")


def _validate_principal(principal_kobo: int) -> None:
    if type(principal_kobo) is not int:
        raise InvalidPayoutQuoteError("Transfer amount must be integer kobo.")
    if not MIN_TRANSFER_KOBO <= principal_kobo <= MAX_TRANSFER_KOBO:
        raise InvalidPayoutQuoteError(
            "Transfer amount must be between ₦50 and ₦10,000,000."
        )
