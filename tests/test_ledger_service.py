from unittest.mock import AsyncMock, MagicMock

import pytest

from app.domain.ledger import JournalDraft, LedgerLineDraft
from app.models.enums import accounttype, entrytype
from app.models.ledger import LedgerAccount
from app.services.ledger_service import (
    DuplicateJournalReferenceError,
    InsufficientLedgerBalanceError,
    LedgerService,
)


def make_account(account_id, account_type, user_id, balance_kobo):
    return LedgerAccount(
        account_id=account_id,
        account_type=account_type,
        user_id=user_id,
        balance_kobo=balance_kobo,
        currency="NGN",
    )


def make_repository(accounts):
    repository = MagicMock()
    repository.get_journal_by_reference = AsyncMock(return_value=None)
    repository.get_accounts_for_update = AsyncMock(return_value=accounts)
    repository.add_journal = MagicMock()
    repository.flush = AsyncMock()
    return repository


@pytest.mark.asyncio
async def test_post_moves_student_proceeds_to_rep_and_persists_balanced_journal():
    student = make_account("student-account", accounttype.student_wallet, "student-1", 9000)
    rep = make_account("rep-account", accounttype.rep_available, "rep-1", 1000)
    repository = make_repository({student.account_id: student, rep.account_id: rep})
    service = LedgerService(repository)
    draft = JournalDraft(
        reference="order:order-1",
        reason="student_order_payment",
        lines=(
            LedgerLineDraft(student.account_id, entrytype.debit, 2500),
            LedgerLineDraft(rep.account_id, entrytype.credit, 2500),
        ),
    )

    journal = await service.post(draft)

    assert student.balance_kobo == 6500
    assert rep.balance_kobo == 3500
    repository.add_journal.assert_called_once()
    repository.flush.assert_awaited_once()
    assert journal.reference == draft.reference


@pytest.mark.asyncio
async def test_post_reserves_rep_proceeds_in_owner_scoped_payout_account():
    available = make_account("rep-available", accounttype.rep_available, "rep-1", 200_000)
    reserved = make_account(
        "rep-reserved", accounttype.rep_payout_in_progress, "rep-1", 0
    )
    repository = make_repository(
        {available.account_id: available, reserved.account_id: reserved}
    )
    service = LedgerService(repository)
    draft = JournalDraft(
        reference="payout:payout-1:reserve",
        reason="reserve_rep_payout",
        lines=(
            LedgerLineDraft(available.account_id, entrytype.debit, 20_000),
            LedgerLineDraft(reserved.account_id, entrytype.credit, 20_000),
        ),
    )

    await service.post(draft)

    assert available.balance_kobo == 180_000
    assert reserved.balance_kobo == 20_000


@pytest.mark.asyncio
async def test_post_credits_rep_clearing_account_for_order_proceeds():
    student = make_account("student-account", accounttype.student_wallet, "student-1", 30_000)
    clearing = make_account("rep-clearing", accounttype.rep_clearing, "rep-1", 0)
    repository = make_repository(
        {student.account_id: student, clearing.account_id: clearing}
    )
    service = LedgerService(repository)
    draft = JournalDraft(
        reference="order:order-clearing:payment",
        reason="student_order_payment",
        lines=(
            LedgerLineDraft(student.account_id, entrytype.debit, 22_000),
            LedgerLineDraft(clearing.account_id, entrytype.credit, 22_000),
        ),
    )

    await service.post(draft)

    assert student.balance_kobo == 8_000
    assert clearing.balance_kobo == 22_000
    repository.add_journal.assert_called_once()
    repository.flush.assert_awaited_once()


@pytest.mark.asyncio
async def test_post_rejects_debit_larger_than_account_balance():
    student = make_account("student-account", accounttype.student_wallet, "student-1", 100)
    rep = make_account("rep-account", accounttype.rep_available, "rep-1", 0)
    repository = make_repository({student.account_id: student, rep.account_id: rep})
    service = LedgerService(repository)
    draft = JournalDraft(
        reference="order:insufficient-funds",
        reason="student_order_payment",
        lines=(
            LedgerLineDraft(student.account_id, entrytype.debit, 101),
            LedgerLineDraft(rep.account_id, entrytype.credit, 101),
        ),
    )

    with pytest.raises(InsufficientLedgerBalanceError):
        await service.post(draft)

    repository.add_journal.assert_not_called()
    repository.flush.assert_not_awaited()


@pytest.mark.asyncio
async def test_post_rejects_duplicate_reference_before_account_locking():
    repository = make_repository({})
    repository.get_journal_by_reference.return_value = MagicMock()
    service = LedgerService(repository)
    draft = JournalDraft(
        reference="order:already-posted",
        reason="student_order_payment",
        lines=(
            LedgerLineDraft("student-account", entrytype.debit, 100),
            LedgerLineDraft("rep-account", entrytype.credit, 100),
        ),
    )

    with pytest.raises(DuplicateJournalReferenceError):
        await service.post(draft)

    repository.get_accounts_for_update.assert_not_awaited()
