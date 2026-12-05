# Provider-Independent Ledger Core Design

> **Status:** Core posting foundation implemented; business-flow integrations remain planned.
> **Scope:** ledger accounts, balanced journals, ownership boundaries, and atomic posting. This design does not implement Paystack DVA funding or external rep payouts.

## Implementation status

The provider-independent posting foundation is now present in:

- `app/domain/ledger.py` — immutable journal drafts and pure amount/balance validation.
- `app/repositories/ledger.py` — reference lookup, deterministic row locking, inserts, and flush; it does not commit.
- `app/services/ledger_service.py` — normal-balance updates, nonnegative-balance checks, account-type directions, and journal posting.
- `app/models/ledger.py` and migration `e83d5b0f7c21` — owner-scope constraints, user-owned versus system-owned account rules, distinct rep proceeds/reserve accounts, and deferred PostgreSQL triggers that reject unbalanced or underspecified journals at commit.

The foundation is not wired into order placement, wallet-funding webhooks, or rep payouts yet. Those flows still require separate migrations and cutovers; the legacy wallet balance and order-bound transfer path remain in place until that work is completed.

## Current schema and code review

### What already exists

- `LedgerAccount` stores account type, optional user owner, currency, and a mutable `balance_kobo`.
- `Journal` groups entries under a unique reference and reason.
- `JournalEntry` stores positive kobo amounts and a debit/credit direction.
- `WebhookRepository` has some `SELECT ... FOR UPDATE` methods.
- Webhook funding currently creates a two-line journal and updates the wallet, student ledger account, and provider ledger account in one SQLAlchemy session.

### Gaps against the confirmed product flow

1. **Two mutable student balances:** the `wallet` table and the student `LedgerAccount` both store a balance. `WalletService` reads `wallet.balance_kobo`; the webhook mutates both. They can drift and make reconciliation ambiguous. The ledger account should become the financial source of truth; any wallet table retained during transition must be a read projection, not a second authority.
2. **Generic posting service added:** the shared service enforces minimum line count, one currency, positive amounts, debit/credit equality, supported balance directions, and nonnegative cached balances. PostgreSQL deferred constraint triggers independently enforce at least two lines and debit/credit equality at commit.
3. **Legacy callers still bypass the posting boundary:** `LedgerAccount.balance_kobo` can still be changed independently of journal entries by existing webhook code. The new service couples these writes atomically when used; funding and order paths still need cutover, followed by reconciliation from immutable entries.
4. **Account ownership is enforced at schema level:** student, rep, payout-reserve, and cashback-beneficiary accounts require a user owner; platform and Paystack system accounts require no user owner. A partial unique index closes the nullable-owner uniqueness gap for system accounts. Rep available proceeds and payout reservations use distinct account types.
5. **The order path has no ledger movement:** `OrderService.place_order` creates a pending order with a hard-coded ₦50 fee, but does not debit the student wallet or credit rep proceeds. This contradicts the clarified internal-ledger purchase flow.
6. **Transfer attempts belong to the wrong aggregate:** `TransferAttempt` references `order_id` and limits attempts to three. A rep's external withdrawal is a separate payout, not an order transfer. Do not extend this table into payout handling without first separating the payout aggregate and its attempt policy.
7. **Webhook payout handling follows the old flow:** `PaystackWebhookService` looks up a transfer attempt by order, changes order payment status, and allocates provider fees using the previous order-fee split. It must not be reused as the future rep-withdrawal lifecycle unchanged.
8. **Webhook balance locking is incomplete:** wallet funding locks the legacy `wallet` row but the student ledger account and system Paystack account are not locked before their cached balances are changed. Account creation can also race when no account row exists yet.

These findings describe the inspected checkout; they are not reasons to delete existing migrations or history. Existing paths should be cut over in small, reversible steps after callers and staging data are reviewed.

## Proposed ledger-core boundary

### Models

Keep the ledger generic and provider-neutral:

- **Ledger account:** owner scope, account type, currency, and a cached kobo balance. User-owned accounts have the owning `user_id`; system accounts have a distinct system scope. Enforce one account per `(owner scope, account type, currency)` without relying on nullable-column uniqueness.
- **Journal:** unique internal reference, event kind, source object/reference, actor where applicable, and creation time. A journal is immutable after it is posted; corrections use a linked reversal journal.
- **Journal entry:** journal, account, debit/credit side, positive integer kobo amount, and optional line description/provider detail. A journal must contain at least two lines and balance per currency.
- **Request idempotency:** retain the existing scoped idempotency mechanism for client retries. Provider event deduplication remains keyed to the provider event/transaction identity. These solve different retry sources and should not be collapsed into a single key.

Account categories required by the current money map:

| Category | Owner scope | Use |
|---|---|---|
| Student wallet | One student | Spendable student balance |
| Rep available proceeds | One rep | Order proceeds belonging only to that rep |
| Rep payout in progress | One rep | That rep's funds reserved for an unresolved withdrawal |
| Platform service revenue | CampusPay | Approved order service-charge revenue |
| Cashback obligation | CampusPay / beneficiary dimension | Only if a funded cashback policy is approved |
| Paystack-held asset | CampusPay system scope | Pooled provider-held value; never a user balance |

No order-to-rep bank transfer account is needed in the order posting. DVA and transfer details stay in provider-facing records and adapters, outside the generic ledger rules.

### Layers and responsibilities

```text
API route
  └─ validates/authenticates request; maps response/errors
Application service (OrderService / PayoutService / FundingService)
  └─ owns use case and one database transaction boundary
LedgerService
  └─ validates a journal draft and applies its debit/credit effects
LedgerRepository
  └─ locks/loads account rows, inserts journal + lines, updates cached balances
Provider adapter (later, separate)
  └─ Paystack request/response mapping; never implements ledger ownership rules
```

The ledger service must not call a provider. Application services may prepare a journal draft, but all money postings pass through this one service so no route, webhook, or domain service can create an unbalanced posting ad hoc.

### Posting and transaction invariants

1. Accept only positive integer kobo amounts; reject zero, negatives, floats, mixed currencies, missing accounts, and journals whose debit and credit totals differ.
2. Lock all affected account rows in a deterministic order within the same transaction. Check owner-specific available balances after locking and before posting debits.
3. Insert the journal and all entries, update each cached account balance, and persist the business/idempotency state in one database transaction. Any failure rolls back the whole unit.
4. Never hold database locks while waiting on an HTTP call. The future payout flow first commits a rep-owned reservation, calls Paystack outside the transaction, then records a confirmed result or safely retains the reservation for an unknown result.
5. Never edit or delete posted journal lines. Use linked reversals with a unique reference and a reason.
6. Enforce ownership in application/domain rules: a rep debit may use only that rep's available proceeds; student and other-rep account IDs supplied by clients are never accepted as funding sources.
7. Treat cached account balances as a performance projection maintained only by the posting service. Provide reconciliation/rebuild logic from immutable entries; do not expose direct balance mutation to other modules.

## Safe implementation sequence

1. **Schema decision:** account owner scope and rep payout reservation accounts are now represented. Journal source metadata and canonical-balance cutover remain open. Preserve old columns/tables until every caller is migrated.
2. **Pure ledger rules:** implemented in the journal-draft/domain layer.
3. **Repository and service:** implemented with deterministic account locking and caller-owned transactions. A unique-reference race is translated to a domain error; the caller must roll back the failed transaction.
4. **Database migration:** migration `e83d5b0f7c21` renames `rep_account` to `rep_available`, adds payout/cashback account types, enforces owner scope, uniquely indexes system-owned accounts, and installs deferred PostgreSQL journal-balance triggers. It does not remove legacy balances or transfer attempts. SQLite local schemas rely on the service layer for journal balance validation because SQLite has no deferred constraint triggers.
5. **Integration points later:** migrate wallet funding and student order posting separately. Add rep payout records/attempts as a separate aggregate only after the payout state and retry rules are approved.

## Deferred decisions and launch gates

- Wallet funding gross/net semantics, actual Paystack fee fields, and who bears funding fees.
- Final per-order student charge, allocation, cashback budget, and accounting classification.
- Refund funding after a rep has withdrawn proceeds.
- Rep payout attempt limit, retry schedule, provider fee quote/variance behavior, destination support, and settlement/available-balance semantics.
- Paystack approval, legal review, and accountant treatment before any live money path.

The provider-independent ledger core can be built and exercised with mock records before these provider-facing questions are resolved, but unresolved product/accounting postings must remain disabled rather than guessed.
