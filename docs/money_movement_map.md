# CampusPay Money Movement Map

> **Status:** Design baseline; internal order posting, payout quote/reservation, and conservative payout webhook reconciliation are implemented locally. Provider transfer submission, recipient verification, funding-fee handling, and launch approval remain open.
> **Audience:** backend engineers, reviewers, finance advisers.
> **Purpose:** describe the ledger effects and safety rules for each funds event. This document supplements `product_context.md` and `decision_records.md`; it does not authorize live payment processing.

## Ledger terms

- Money is stored as integer kobo. Never calculate balances with floating-point values.
- A **journal** is one immutable, balanced record of a money event. Its total debits must equal its total credits.
- Student wallets and rep proceeds are liabilities CampusPay owes. A debit to one of these liability accounts reduces the amount owed; a credit increases it.
- Paystack may hold funds in CampusPay's pooled merchant balance. That does not make every ledger balance available to every user: each rep payout must be fully attributable to that rep's own proceeds.
- Store provider references, fee details, actor, event time, and idempotency identity alongside the journal. Do not rely on a mutable displayed balance as the audit record.

## Posting map

### 1. Student wallet funding

**Trigger:** a verified Paystack event confirms an incoming payment to the student's DVA.

**Required controls:** validate the webhook signature; deduplicate on the provider event/transaction identity; verify the DVA belongs to the student; write the journal, wallet balance effect, and processed-event record atomically. A repeated event must not credit the wallet twice.

**Posting:** the webhook currently credits the amount reported by the verified Paystack event. Before real-money launch, confirm what that amount represents (gross or net), actual fee fields, and who bears the funding charge. Keep gross received, actual fee, and net wallet credit distinct. Do not infer a fee from a public rate or invent a net amount.

**Open decision:** whether the student wallet is credited with the gross deposit or the amount remaining after the actual provider charge, and how the charge is shown to the student.

### 2. Student order paid from wallet

**Trigger:** an authorized student confirms an order and has enough wallet balance.

**Implemented posting while service-charge and cashback policy remain unsettled:**

The current checkout uses the item's listed price with no additional service charge. It creates the order, posts one balanced wallet-to-rep journal, updates the legacy wallet balance projection, caches the idempotent response, and commits them in one database transaction. Payment becomes approved only after the journal has been posted. A student/ledger balance mismatch is rejected for reconciliation rather than silently opening the ledger at a nonzero balance. No Paystack transfer occurs during checkout.

The fee-free behavior is a temporary engineering default, not a final commercial decision. Do not add a charge, split, or cashback posting until its policy is approved.

The core posting is:

| Debit | Credit |
|---|---|
| Student wallet liability: total amount charged to the student | Rep available proceeds: item amount owed to the rep; plus any separately approved fee/revenue accounts |

The exact student total and any fee/reward split are not fully settled in this document. Once the commercial terms are approved, snapshot the item price, student charge, rep proceeds, and CampusPay revenue on the order. Do not recompute an existing order using a later fee policy.

**Required controls:** lock or atomically guard the student's wallet before checking and debiting it; reject an insufficient balance; create the order, journal, and idempotency record in one database transaction. One checkout/order receives one service charge regardless of item quantity, as clarified by the owner. The rep's proceeds become available when the order payment is confirmed; delivery scanning does not release or delay them.

### 3. Delivery QR scan

**Trigger:** the rep associated with the order scans its valid QR.

**Posting:** none. Record delivery evidence only. The scan must not debit or credit a wallet, change rep payout eligibility, or initiate a payout. Enforce order/rep match and single use.

### 4. Rep payout — reserve funds

**Trigger:** a rep confirms a payout and the rep-specific available balance covers the selected payout mode and costs.

For the all-available example, reserve the rep's entire ₦200,000:

| Debit | Credit |
|---|---|
| That rep's available proceeds liability: ₦200,000 | Payout-in-progress liability for that rep: ₦200,000 |

This reclassifies the same obligation; it does not create or destroy value. Lock/reserve against that rep's balance and persist one unique payout reference before calling the provider. Never reserve another rep's proceeds or a student's wallet balance to cover this payout.

### 5. Rep payout — provider confirms success

For ₦200,000 total rep proceeds with ₦100 total costs under **Withdraw all available**, the provider transfer principal is ₦199,900:

| Debit | Credit |
|---|---|
| That rep's payout-in-progress liability: ₦200,000 | Paystack-held asset decrease: ₦199,900 principal + ₦100 provider costs |

The rep's liability falls by ₦200,000 total. The supplier receives ₦199,900. Record the principal, transfer fee, and stamp duty as separate provider-reconciliation components even though they reduce the same pooled asset. Paystack's [published Nigeria transfer schedule](https://support.paystack.com/en/articles/2130370) currently lists a ₦50 fee above ₦50,000 and a separate [₦50 stamp duty](https://support.paystack.com/en/articles/7573314) on transfers of ₦10,000 and above. The fee quote is snapshotted with a payout reservation and remains an estimate until confirmed against CampusPay's integration and transfer result.

For **Send an exact amount**, a ₦200,000 supplier transfer with ₦100 costs requires ₦200,100 from that rep. Reserve ₦200,100 from that rep's available proceeds. Reject the request if the rep does not have enough. On success, clear that full reserved liability against the provider asset reduction of ₦200,100 (₦200,000 principal + ₦100 costs).

### 6. Rep payout — failure or unknown result

- **Confirmed terminal failure/reversal:** restore the exact reserved amount to the same rep's available proceeds once. Record a reversing/release journal linked to the original payout; do not create a second payout attempt until the prior provider outcome is conclusive.
- **Pending/timeout/unknown:** leave the amount in payout-in-progress. Query the existing provider reference and reconcile it; do not release the reservation or submit a duplicate transfer just because the response was lost.
- **Duplicate webhook/request:** idempotency must make the second handling a no-op.

## Cross-cutting reconciliation and safety rules

1. Every journal balances in kobo and is immutable; corrections use linked reversal entries rather than edits/deletes.
2. A user-facing balance is derived from that user's ledger accounts. A rep's balance includes only proceeds from orders routed through that rep, less that rep's payouts and any explicitly approved adjustments.
3. Pooled Paystack cash is reconciled to provider statements and transfer records, while liabilities and obligations are reconciled by owner/account: student wallet balances, each rep's available and in-progress payout balances, cashback obligations if enabled, and other payables. Do not use a simple comparison of total user balances to one Paystack balance as the only invariant; track funds in settlement/transit and CampusPay revenue/assets separately.
4. Provider acceptance is not proof of final success. Keep payout reservations until a conclusive provider status is received and reconciled.
5. QR delivery status is independent of the financial ledger and never acts as escrow release.

## Decisions still required before their postings are implemented

- Paystack webhook meaning for gross amount, net amount, and fee fields; actual account-specific funding fee and who bears it.
- Final per-order student service charge, allocation, and cashback value/budget/accounting treatment. Cashback must not be issued until the campaign rules and funding source are approved.
- Refund/dispute handling after rep proceeds have been paid out. A support ticket is the workflow, but the party that funds any refund/shortfall is not yet decided.
- Paystack transfer entitlement, settlement timing, CampusPay account-specific fee/duty behavior, and transfer reference/status behavior.
- Finance/accountant review of revenue, provider fee, tax, and payout journal classifications before real-money launch.

## Next implementation boundary

Implement Paystack recipient validation and transfer submission after reservation commits. Transfer success/failure events resolve the payout by its stable reference and never mutate an order. A confirmed failure releases the reserve to the same rep. A success only settles automatically when both amount and reported fees match the reservation; mismatches and reversals remain held for manual reconciliation. Do not enable real payouts until Paystack transfer entitlement and actual account charges are confirmed; do not enable real DVA credits until DVA access is approved.
