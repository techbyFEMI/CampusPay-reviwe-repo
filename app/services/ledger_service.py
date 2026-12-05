"""Business rules for balanced ledger postings and account balance safety."""

import uuid

from sqlalchemy.exc import IntegrityError

from app.domain.ledger import JournalDraft, validate_journal_draft
from app.models.enums import accounttype, entrytype
from app.models.ledger import Journal, JournalEntry
from app.repositories.ledger import LedgerRepository


class LedgerPostingError(Exception):
    """A valid journal could not be posted against the current ledger state."""


class LedgerAccountNotFoundError(LedgerPostingError):
    """One or more account IDs in the journal do not exist."""


class DuplicateJournalReferenceError(LedgerPostingError):
    """A journal already exists for the supplied internal reference."""


class UnsupportedLedgerAccountError(LedgerPostingError):
    """The account type has no configured balance direction."""


class InsufficientLedgerBalanceError(LedgerPostingError):
    """A posting would make a ledger account balance negative."""


_CREDIT_NORMAL_ACCOUNTS = {
    accounttype.student_wallet,
    accounttype.rep_available,
    accounttype.rep_clearing,
    accounttype.rep_payout_in_progress,
    accounttype.platform_revenue,
    accounttype.cashback_obligation,
}
_DEBIT_NORMAL_ACCOUNTS = {accounttype.external_paystack}


class LedgerService:
    """Posts balanced journals; the application service owns commit and rollback."""

    def __init__(self, repository: LedgerRepository):
        self.repository = repository

    async def post(self, draft: JournalDraft) -> Journal:
        validate_journal_draft(draft)

        existing = await self.repository.get_journal_by_reference(draft.reference)
        if existing is not None:
            raise DuplicateJournalReferenceError(
                "A journal already exists for this reference."
            )

        account_ids = {line.account_id for line in draft.lines}
        accounts = await self.repository.get_accounts_for_update(account_ids)
        if set(accounts) != account_ids:
            raise LedgerAccountNotFoundError("One or more ledger accounts do not exist.")

        currencies = {account.currency for account in accounts.values()}
        if len(currencies) != 1:
            raise LedgerPostingError("A journal cannot mix currencies.")

        balance_changes: dict[str, int] = {account_id: 0 for account_id in account_ids}
        for line in draft.lines:
            account = accounts[line.account_id]
            if account.account_type in _CREDIT_NORMAL_ACCOUNTS:
                balance_changes[line.account_id] += (
                    line.amount_kobo
                    if line.entry_type == entrytype.credit
                    else -line.amount_kobo
                )
            elif account.account_type in _DEBIT_NORMAL_ACCOUNTS:
                balance_changes[line.account_id] += (
                    line.amount_kobo
                    if line.entry_type == entrytype.debit
                    else -line.amount_kobo
                )
            else:
                raise UnsupportedLedgerAccountError(
                    f"No balance direction is configured for {account.account_type.value}."
                )

        for account_id, change in balance_changes.items():
            if accounts[account_id].balance_kobo + change < 0:
                raise InsufficientLedgerBalanceError(
                    "The journal would make a ledger account balance negative."
                )

        journal_id = str(uuid.uuid4())
        journal = Journal(
            journal_id=journal_id,
            reference=draft.reference,
            reason=draft.reason,
        )
        entries = [
            JournalEntry(
                journal_id=journal_id,
                account_id=line.account_id,
                entry_type=line.entry_type,
                amount_kobo=line.amount_kobo,
            )
            for line in draft.lines
        ]

        for account_id, change in balance_changes.items():
            accounts[account_id].balance_kobo += change

        self.repository.add_journal(journal, entries)
        try:
            await self.repository.flush()
        except IntegrityError as exc:
            if _is_journal_reference_conflict(exc):
                # A failed flush invalidates this transaction. The caller must
                # roll it back before reusing the session.
                raise DuplicateJournalReferenceError(
                    "A journal already exists for this reference."
                ) from exc
            raise
        return journal


def _is_journal_reference_conflict(error: IntegrityError) -> bool:
    constraint_name = getattr(getattr(error.orig, "diag", None), "constraint_name", None)
    if constraint_name == "uq_journals_reference":
        return True
    # SQLite reports conflicting columns instead of a named constraint.
    return "UNIQUE constraint failed: journals.reference" in str(error.orig)
