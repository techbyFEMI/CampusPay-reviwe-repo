# CampusPay Phase 1: Decision Records

> **Phase**: 1 — Decision Records  
> **Date**: 2026-10-07 (Updated)  
> **Status**: Updated to align with authoritative `CampusPay Product Context`.

Each record follows the format from Section 7 of the working prompt and reflects the authoritative decisions in `docs/product_context.md`.

---

## DR-01: Money Representation — Integer Kobo BIGINT

**Decision:**  
All monetary values in the database, domain layer, and service layer are stored and computed as `BIGINT` representing **kobo** (100 kobo = ₦1). Currency is stored as `NGN`. Values are converted to naira strings only at the API display boundary.

**Why:**  
Integer kobo prevents floating-point inaccuracies. Paystack API operates in integer minor units. The proposed order charge and cashback policy is recorded in DR-09 and remains pending owner approval; do not implement it until approved.

**Failure it prevents:**  
Floating-point truncation errors, unbalanced journals, and accidental use of an unapproved fee formula.

**Confidence:** `verified` — monetary representation is settled; DR-09 contains a proposed fee/reward policy awaiting approval.

---

## DR-02: ID Strategy — Application-Generated UUIDs (v4)

**Decision:**  
All primary keys (`order_id`, `user_id`, `journal_id`, `transfer_attempt_id`) are `UUID v4` strings generated in the Python application layer before DB insertion (`str(uuid.uuid4())`).

**Why:**  
Generating UUIDs in the application layer enables constructing domain objects, journals, and idempotency records atomically before executing database operations.

**Failure it prevents:**  
Idempotency records failing to write in the same transaction as an order because the order ID is not known until after database auto-increment.

**Confidence:** `verified` — application design requirement for atomic transaction boundaries.

---

## DR-03: Ledger & Account Model — Owner-Scoped Proceeds and Payouts

**Decision:**  
The double-entry ledger must distinguish these owner-scoped accounts:

| Account Type | Owner | Purpose |
|---|---|---|
| `STUDENT_WALLET` | Student | Student's spendable wallet balance |
| `REP_AVAILABLE` | Individual rep | Proceeds earned only from orders routed through that rep and available for withdrawal |
| `REP_PAYOUT_IN_PROGRESS` | Individual rep | That rep's proceeds reserved while a payout is unresolved |
| `PLATFORM_REVENUE` | Platform | CampusPay service-charge allocation; proposed amount depends on the cashback switch as recorded in DR-09 |
| `CASHBACK_OBLIGATION` | Platform / student beneficiary | Student reward obligation only when the approved cashback policy is enabled |
| `PAYSTACK_ASSET` | System | CampusPay's pooled provider-held funds; not a user-owned or cross-subsidy balance |

### Transaction Postings:
1. **Wallet Funding:** a verified DVA event credits the student wallet once; exact gross/net/fee postings remain open pending provider payload and fee-bearer confirmation.
2. **Order Payment:** debit the student's wallet liability and credit that rep's available proceeds plus the approved service-charge and cashback allocations in one balanced ledger transaction. The proposal is in DR-09 and is not active until approved. This is an internal ledger movement; no Paystack transfer is made per order.
3. **Rep Withdrawal:** reserve proceeds from that rep's available account into that rep's payout-in-progress account. On success, debit the payout liability and credit the pooled Paystack asset for the provider's total debit (principal plus fees). On confirmed failure/reversal, restore the amount to the same rep.

**Why:**  
No escrow account. Student wallet is debited and rep proceeds are credited within CampusPay at order payment; delivery confirmation is separate. A later rep withdrawal is a different financial event.

**Confidence:** `verified` — from `docs/product_context.md` §*Roles, accounts, and catalog* & §*Intended payment and delivery flow*.

---

## DR-04: Order, Delivery, and Rep Payout States — Separate Processes

**Decision:**  
Order payment and delivery remain separate. Rep payout is a separate process with its own state; it does not change the order state.

```
Order Payment: PENDING → PAID | FAILED
Delivery:      AWAITING_DELIVERY → DELIVERED
Rep Payout:    REQUESTED → IN_PROGRESS → SUCCEEDED | FAILED | REVERSED
```

### Transition Rules:
1. **Order Payment:** atomically debit the student's wallet and credit the rep's available proceeds. Do not call Paystack Transfer per order.
2. **Rep Withdrawal:** reserve funds only from the requesting rep's available proceeds. On confirmed success, debit that rep by the full total payout cost. On definitive failure/reversal, restore that rep's reserve. Retry count/policy remains open and must be decided before implementing retries. Pending/unknown outcomes remain reserved until the same provider reference is reconciled.
3. **QR Delivery:** a valid one-time scan by the rep associated with the purchased item records delivery only. It does not trigger payment or change proceeds availability. An order can be paid while still awaiting delivery.
4. **No Escrow / No Expiry:** orders waiting for delivery do not expire. No no-show penalties or penalty charges exist.

**Why:**  
Prevents an external rep withdrawal from being confused with a student's internal order payment or QR delivery, and prevents provider retries from duplicating or misallocating proceeds.

**Confidence:** `verified` — from `docs/product_context.md` §*Intended payment and delivery flow*.

---

## DR-05: Idempotency Contract — Scoped Key + Payload Hash + Cached Response

**Decision:**  
All financial endpoints (`POST /api/v1/orders`, webhooks, transfer retries) enforce idempotency using `idempotency_keys` table:

| Column | Type | Description |
|---|---|---|
| `caller_user_id` | `VARCHAR` | Authenticated user / system caller |
| `idempotency_key` | `VARCHAR` | Client or system generated key |
| `payload_hash` | `CHAR(64)` | SHA-256 hex of request payload |
| `response_body` | `JSONB` | Cached response body |
| `response_status` | `SMALLINT` | Cached HTTP status |
| `created_at` | `TIMESTAMPTZ` | Timestamp |

**Behaviour:**
- **Same key + same hash**: Return cached response directly without re-executing business logic.
- **Same key + different hash**: Return `409 Conflict`.
- **Atomic execution**: Idempotency record and journal/order mutations are committed in the same database transaction.

**Confidence:** `verified` — required for financial integrity across network retries and webhook retries.

---

## DR-06: Identity Verification & PII Protection — Verification Ref Only

**Decision:**  
Raw NIN and BVN numbers are **never stored** in the database or written to log files. Only opaque provider verification reference IDs (`nin_verification_ref`, `bvn_verification_ref`), verification status, timestamp, and server-keyed HMAC hashes (for deduplication) are stored.

**Confidence:** `verified` — security requirement for student data protection.

---

## DR-07: Service Architecture & Transaction Boundary (Hammet-Core Pattern)

**Decision:**  
Adopt the service layer architecture studied in `hammet-core`:
1. **Repositories** (`db/repository/`): Pure DB query execution using SQLAlchemy async sessions.
2. **Services** (`services/`): Business logic, domain rules, and unit-of-work transaction boundaries.
3. **Routers/API** (`api/v1/`): FastAPI routes handling request validation, auth dependency injection, and mapping service results to DTOs.
4. **External Provider Calls**: Paystack API requests execute *outside* the DB transaction boundary to prevent holding database locks across HTTP round-trips.

**Confidence:** `verified` — alignment with repository architecture standards and `hammet-core` design reference.

---

## Open Integration Questions (Paystack & Provider Boundary)

| # | Question | Impact Phase |
|---|---|---|
| **OQ-1** | Exact Paystack API route for paying into a Rep's DVA created under the same business account | Phase 4 (Paystack Adapter) |
| **OQ-2** | Paystack's applicable fees for wallet funding and external rep payouts, including stamp duty and the amount actually debited from the integration balance | Phase 4 (Paystack Adapter) |

---

## DR-08: Rep Withdrawals — Payout Costs Come From the Rep's Proceeds

**Decision:**
The payout principal and provider fees/stamp duty must be funded entirely by the rep's own available proceeds. Paystack executes transfers from CampusPay's pooled merchant balance, but the ledger must attribute the total payout cost to that rep. Student wallet funds, another rep's proceeds, and CampusPay revenue must not subsidize it. Provide two explicit payout choices:

1. **Send an exact amount:** the entered amount is the supplier's transfer principal. The rep's total debit is the principal plus confirmed/quoted payout costs. Reject the request if the rep's available proceeds cannot cover that total.
2. **Withdraw all available:** the rep's total debit is their available proceeds, and the supplier receives the balance after payout costs.

**Example:**
With ₦200,000 available and ₦100 in total costs, **withdraw all** sends ₦199,900 to the supplier and debits ₦200,000 from that rep. Under **send an exact amount**, a ₦200,000 supplier payment requires ₦200,100 from that rep; reject it if their available proceeds are only ₦200,000. If provider costs differ from the quote, reconcile the actual principal, fees, and total debit before finalizing the payout state; do not silently charge unrelated balances.

**Product requirements:**
- Show principal, transfer fee, stamp duty, total rep debit, and remaining rep proceeds before confirmation.
- Lock/reserve funds against the requesting rep's available-proceeds balance. Enforce the sufficient-balance check and release the reservation only after a confirmed failure; keep it reserved for unknown outcomes until the same transfer is reconciled.
- Do not mark a payout complete or release its reserved balance until the provider outcome is confirmed. Resolve unknown outcomes by querying the existing transfer reference before retrying.
- Paystack's published Nigeria schedule currently lists ₦10 for transfers up to ₦5,000, ₦25 for ₦5,001–₦50,000, and ₦50 above ₦50,000. A separate ₦50 stamp duty applies to transfers of ₦10,000 and above. The public schedule supports the ₦100 cost in the ₦200,000 example, but confirm CampusPay's integration treatment and actual transfer events before real payouts.

**Confidence:** `payout choices and allocation guard confirmed; public tariff checked, integration behavior unverified` — the owner confirmed both payout choices and that payout costs must only reduce the paying rep's own available proceeds on 2026-10-23. Paystack's [published transfer price](https://support.paystack.com/en/articles/2130370) and [stamp-duty rule](https://support.paystack.com/en/articles/7573314) were reviewed on 2026-10-24; validate them against the CampusPay integration before production.

---

## DR-09: Order Service Charge and Cashback Switch

**Status:** `approved — implementation in progress`
**Prepared:** 2026-10-26

### Decision

- Charge **₦20 (2,000 kobo) once per successful order**, regardless of the number of units in the order.
- Award **₦5 (500 kobo) cashback per successful order** only when the cashback switch is enabled.
- The service charge remains **₦20 when cashback is disabled**. With cashback off, award zero cashback and allocate the full ₦20 service charge to CampusPay. With cashback on, allocate ₦5 to the cashback reward and ₦15 to CampusPay. These figures describe the order-level allocation before any separately approved costs or accounting treatment.
- The switch is global and server-side, named `CASHBACK_ENABLED`, and defaults to `false`. It controls only future cashback awards. It does not turn the service charge, DVA provisioning, or unrelated features on or off.
- Proposed runtime control: store the setting in the CampusPay database, read it as part of order processing, and allow changes only through an authorized, audited operator action. A change affects new orders after the setting update; it does not alter in-flight or completed orders. Do not assign cashback by user-level experiment or frontend-controlled flag.
- Cashback applies only to a successful order whose payment journal and order state commit. Failed, rejected, or rolled-back orders receive no cashback. Retries of the same order must not create another reward. Turning the switch off does not claw back previously awarded cashback or create retroactive rewards when switched on again.
- Snapshot the charged fee, cashback amount actually awarded (0 or 500 kobo), and policy version/state on the order or an equivalently durable transaction record. Post the order and cashback through balanced, idempotent ledger entries in the same database transaction.
- The backend is authoritative. The frontend always displays the server-provided ₦20 service charge; it displays the cashback amount/claim only when the backend response says cashback is awarded. The frontend cannot change the switch or calculate the financial amounts.

### Why

The service charge is intended to fund the cashback allocation while remaining a disclosed order charge. A server-side, auditable switch allows operators to stop future cashback awards quickly without redeploying or changing frontend code, while preserving the service-charge rule and all historical order accounting.

### Failure it prevents

Duplicate rewards on retries, client-side manipulation of cashback, changing the terms of completed orders when the switch changes, and untracked allocation of the service charge.

### Implementation prerequisites

1. Add the audited runtime setting and an admin-only operator control; missing or unreadable flag state must not award cashback.
2. Add durable order snapshots and balanced/idempotent ledger posting for the ₦20 charge and optional ₦5 reward.
3. Update the API contract so the frontend renders server-returned amounts; do not expose a client-side toggle.
4. Verify both switch states, duplicate requests, transaction rollback, and concurrent setting changes against PostgreSQL before enabling in the pilot.

**Confidence:** `business amounts and switch semantics approved; implementation and PostgreSQL verification in progress.` The owner confirmed on 2026-10-26 that the order remains subject to the service charge when cashback is off and approved the database-backed, audited switch defaulting off.
