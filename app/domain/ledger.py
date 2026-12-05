"""Pure value objects and validation for ledger journal postings."""

from dataclasses import dataclass

from app.models.enums import entrytype


@dataclass(frozen=True, slots=True)
class LedgerLineDraft:
    account_id: str
    entry_type: entrytype
    amount_kobo: int


@dataclass(frozen=True, slots=True)
class JournalDraft:
    reference: str
    reason: str
    lines: tuple[LedgerLineDraft, ...]


class InvalidJournalError(ValueError):
    """The proposed journal violates basic double-entry requirements."""


def validate_journal_draft(draft: JournalDraft) -> None:
    """Validate required fields, integer amounts, and equal debit/credit totals."""
    if not isinstance(draft, JournalDraft):
        raise InvalidJournalError("A journal draft is required.")
    if type(draft.reference) is not str or type(draft.reason) is not str:
        raise InvalidJournalError("Journal reference and reason must be text.")
    if not draft.reference.strip():
        raise InvalidJournalError("Journal reference is required.")
    if not draft.reason.strip():
        raise InvalidJournalError("Journal reason is required.")
    if type(draft.lines) is not tuple:
        raise InvalidJournalError("Journal entries must be an immutable tuple.")
    if len(draft.lines) < 2:
        raise InvalidJournalError("A journal must contain at least two entries.")

    debit_total = 0
    credit_total = 0
    for line in draft.lines:
        if not isinstance(line, LedgerLineDraft):
            raise InvalidJournalError("Every journal entry must be a ledger line draft.")
        if type(line.account_id) is not str or not line.account_id.strip():
            raise InvalidJournalError("Every journal entry must name an account.")
        # bool is a subclass of int in Python, so require the exact type.
        if type(line.amount_kobo) is not int or line.amount_kobo <= 0:
            raise InvalidJournalError("Journal amounts must be positive integer kobo.")
        if not isinstance(line.entry_type, entrytype):
            raise InvalidJournalError("Journal entry type must be debit or credit.")
        if line.entry_type == entrytype.debit:
            debit_total += line.amount_kobo
        elif line.entry_type == entrytype.credit:
            credit_total += line.amount_kobo
        else:
            raise InvalidJournalError("Journal entry type must be debit or credit.")

    if debit_total != credit_total:
        raise InvalidJournalError("Journal debits and credits must balance.")
