# Paystack API behavior used by CampusPay

This note records the provider behavior relevant to the current integration. It
is based on the application adapters, Paystack's published API documentation,
and the live payout evidence shared on 12 November 2026. Provider behavior can
vary by account configuration; the integration must validate actual responses
and preserve enough evidence to reconcile them.

## Integration map

| CampusPay call | Paystack behavior to account for | CampusPay handling |
|---|---|---|
| `GET /bank` | Returns the provider's current bank list. Bank codes come from Paystack and are not permanent app constants. | Populate bank choices from the API and cache briefly; resolve the selected account before quoting. [List Banks](https://paystack.com/docs/api/miscellaneous/) |
| `GET /bank/resolve` | Resolves the bank code and account number to an account name. A resolved name is confirmation of the supplied account details, not proof that a later transfer will succeed. | Compare the name again at payout confirmation and require the rep to confirm the quoted destination. [Resolve Account](https://paystack.com/docs/api/verification/) |
| `POST /transferrecipient` | Creates a reusable beneficiary; Paystack says duplicate account details can return the existing recipient. This is not the transfer itself. | Validate the returned recipient code and returned account details; only then use that code for a transfer. [Transfer Recipients](https://paystack.com/docs/api/transfer-recipient/) |
| `POST /transfer` | Accepts the transfer **principal** in kobo, recipient code, unique reference, source, and reason. A successful HTTP response can still have transfer status `pending` or `otp`; it does not mean the beneficiary has received funds. Retries must reuse the same reference. Test transfers are synthetic and return success without real bank processing. | Reserve the rep's principal plus quoted costs before calling Paystack. Treat ambiguous network outcomes as unknown, never create a new reference for a retry. [Single Transfers](https://paystack.com/docs/transfers/single-transfers/) |
| `POST /transfer/finalize_transfer` | Completes a transfer when Paystack requires OTP approval. The OTP is provider-side approval, not a different transfer. | Call only for a payout whose initiation returned an OTP state; then await a final webhook or verify result. [Single Transfers](https://paystack.com/docs/transfers/single-transfers/) |
| `POST /webhook/paystack` — `charge.success`, DVA assignment events, and transfer lifecycle events | Paystack may retry failed deliveries; live retries can continue for up to 72 hours. The current docs describe a timestamped `Paystack-Signature` using a `whsec_` secret and also document the older `x-paystack-signature` using the API secret. | Verify raw bytes. Prefer the timestamped format when present, enforce the 5-minute window, accept both signatures during signing-secret rotation, and only use the legacy API-key signature when the modern header is absent. Deduplicate events before financial processing. [Webhooks](https://paystack.com/docs/payments/webhooks/) |
| `POST /webhook/paystack` — `transfer.success`, `transfer.failed`, `transfer.reversed` | Paystack sends final transfer lifecycle events. A `transfer.reversed` event means funds were returned after an earlier debit; it is distinct from failure. The webhook `fee_charged` field is present in provider examples, but a live CampusPay event reported zero even though Paystack later posted a separate fee debit. | Verify the event signature and match its reference and principal. Mark the payout complete and settle the reserved amount immediately on a valid success; reconcile any separate balance-ledger fee privately in the background. Keep `review_required` for principal mismatch, reversals, or unresolved transfer outcome. [Transfer Webhooks](https://paystack.com/docs/transfers/single-transfers/) |
| `GET /transfer/verify/{reference}` | Returns transfer status in `data.status`; the HTTP status describes the API request, not whether the transfer succeeded. The transfer reference is the lookup key. | Check domain, exact reference, status, and principal. Use this as a recovery check, not as the sole source for a separately posted live transfer fee. [Verify a Transfer](https://paystack.com/docs/transfers/single-transfers/) |
| `GET /balance` | Returns available balances by currency in kobo. | Display the configured account's NGN balance and do not confuse it with rep wallet proceeds. [Check Balance](https://paystack.com/docs/api/transfer-control/) |
| `GET /balance/ledger` | Returns paginated balance movements with signed `difference`, `reason`, domain, and timestamps. Paystack's own API collection exposes `page`, `perPage`, `from`, and `to`. | Match fee and stamp-duty rows by exact transfer code and amount; never infer a charge from an overall balance delta. The worker polls this endpoint when a live transfer succeeds but the fee field is zero/missing. [Balance Ledger](https://paystack.com/docs/api/transfer-control/), [Pagination](https://paystack.com/docs/api/pagination/) |
| `POST /dedicated_account/assign` | Requests a dedicated virtual account assignment; the API can return that assignment is in progress. Assignment completion is reported by `dedicatedaccount.assign.success` or `.failed`, separate from a later payment. | Persist the assignment attempt before the network call; reconcile unknown outcomes instead of blindly issuing a duplicate assignment. [DVA Assignment](https://paystack.com/docs/api/dedicated-virtual-account/), [DVA flow and events](https://paystack.com/docs/payments/dedicated-virtual-accounts/) |
| `GET /dedicated_account/{id}` | Fetches an existing provider DVA; it does not create one. | Verify its active/assigned state, environment, and customer identity before linking it to a CampusPay user. [Dedicated Virtual Accounts](https://paystack.com/docs/api/dedicated-virtual-account/) |
| `GET /transaction/verify/{reference}` | Verifies an inbound charge using the reference. The returned amount, currency, status, fees, customer, and domain are provider data and should be checked together. | Only credit the verified net amount (`amount - fees`) after all identity and amount checks pass. [Verify Transaction](https://paystack.com/docs/api/transaction/) |

## Confirmed payout incident

For the live payout shared in the support conversation, Paystack's `transfer.success`
webhook reported the exact principal and `fee_charged: 0`. The Paystack balance
CSV later showed two separate movements tied to the same transfer code: the
principal debit and a `Transfer_Charge` debit of ₦10. CampusPay therefore had
the right total reservation, but it incorrectly treated the webhook's zero fee
as the final fee and left the payout in review.

The permanent handling is:

1. Verify transfer status and exact principal by the provider reference.
2. Keep every successful live payout's reservation held until Paystack's
   balance ledger confirms its charges; a webhook fee value is useful evidence
   but is not treated as the final account debit.
3. Poll the Paystack balance ledger and match `Charge for transfer: <code>`
   and, where applicable, `Stamp Duty for transfer: <code>` for that exact
   transfer code.
4. Settle the existing reservation only when the actual fee and duty match the
   quote. If they differ, leave it in review for an operator; never silently
   overdraw or release the difference.
5. Use the payout row lock plus deterministic journal references so webhook,
   admin reconciliation, and the background worker cannot post the settlement
   more than once.

The published transfer flow says fees are deducted from Paystack Balance and
checks that the balance covers the amount plus fee. The integration's live
ledger is the decisive evidence for the fee actually posted on this account;
the application does not treat its own fee reservation as proof of a Paystack
debit. [How Transfers Work](https://paystack.com/docs/transfers/how-transfers-work/),
[Transfers Pricing](https://support.paystack.com/en/articles/2130370)

## Operational rules

- Secret-key prefix determines whether the request is test or live; keep the
  test key paired with the test database and the live key paired with the live
  database. Never switch one without switching the other.
- Compare provider `domain` to the configured key environment before mutating
  a wallet or payout ledger.
- A timeout or 5xx can mean the provider accepted a request but CampusPay did
  not receive its response. Check by the same idempotency key/reference before
  retrying an external side effect.
- Treat webhook delivery as at-least-once: verify the signature over the raw
  body, deduplicate events, lock financial rows, and use unique journal
  references.
- Fees and stamp duty are distinct outflows. Confirm their actual ledger rows
  and do not assume `fee_charged` includes stamp duty.
- Paystack currently documents two webhook signature headers. The newer
  `Paystack-Signature` is timestamped and uses the webhook signing secret; the
  legacy `x-paystack-signature` uses the API secret and has no timestamp. The
  application must select the verification secret by header, reject stale
  timestamped signatures, and avoid falling back to the legacy scheme when a
  malformed newer header is present. [Webhook signature details](https://paystack.com/docs/payments/webhooks/)
