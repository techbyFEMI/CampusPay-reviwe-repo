import pytest

from app.domain.payouts import (
    InvalidPayoutQuoteError,
    quote_exact_amount,
    quote_withdraw_all,
)


@pytest.mark.parametrize(
    ("principal_kobo", "transfer_fee_kobo", "stamp_duty_kobo"),
    [
        (500_000, 1_000, 0),
        (500_100, 2_500, 0),
        (5_000_000, 2_500, 5_000),
        (5_000_001, 5_000, 5_000),
    ],
)
def test_exact_payout_quote_uses_transfer_bands(
    principal_kobo, transfer_fee_kobo, stamp_duty_kobo
):
    total = principal_kobo + transfer_fee_kobo + stamp_duty_kobo

    quote = quote_exact_amount(principal_kobo, total + 20_000)

    assert quote.transfer_fee_kobo == transfer_fee_kobo
    assert quote.stamp_duty_kobo == stamp_duty_kobo
    assert quote.total_debit_kobo == total
    assert quote.remaining_balance_kobo == 20_000


def test_withdraw_all_200k_debits_full_rep_balance_and_sends_199900():
    quote = quote_withdraw_all(20_000_000)

    assert quote.principal_kobo == 19_990_000
    assert quote.transfer_fee_kobo == 5_000
    assert quote.stamp_duty_kobo == 5_000
    assert quote.total_debit_kobo == 20_000_000
    assert quote.remaining_balance_kobo == 0


def test_withdraw_all_handles_fee_band_step_without_overdrawing():
    quote = quote_withdraw_all(501_100)

    assert quote.principal_kobo == 500_000
    assert quote.total_debit_kobo == 501_000
    assert quote.remaining_balance_kobo == 100


def test_withdraw_all_respects_provider_minimum_amount():
    with pytest.raises(InvalidPayoutQuoteError):
        quote_withdraw_all(5_999)

    quote = quote_withdraw_all(6_000)
    assert quote.principal_kobo == 5_000
    assert quote.total_debit_kobo == 6_000


def test_exact_amount_rejects_when_costs_exceed_rep_balance():
    with pytest.raises(InvalidPayoutQuoteError):
        quote_exact_amount(20_000_000, 20_000_000)


@pytest.mark.parametrize("value", [True, 0, -1, 4_999, 1_000_000_001])
def test_payout_quote_rejects_invalid_or_out_of_range_amount(value):
    with pytest.raises(InvalidPayoutQuoteError):
        quote_exact_amount(value, 2_000_000_000)
