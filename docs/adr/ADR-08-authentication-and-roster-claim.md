# ADR-08: Supabase Authentication and Roster-Based Account Claims

- **Status:** Accepted; backend implementation is in progress on `staging`
- **Date:** 2026-10-16
- **Owners:** CampusPay backend and frontend
- **Audience:** Frontend developers, backend developers, operators
- **Related documents:** [`product_context.md`](../product_context.md), [`decision_records.md`](../decision_records.md), [`deployment.md`](../deployment.md)

## 1. Decision

CampusPay uses **Supabase Auth as the only credential and session provider**.
The backend uses the Supabase Auth Admin API to create identities during
roster-based onboarding, and the Supabase password and refresh-token endpoints
to issue and renew real Supabase sessions. CampusPay does not mint user JWTs.

Neon PostgreSQL remains the source of truth for CampusPay domain data: student
and rep profiles, department assignments, roster claims, wallets, products,
orders, and ledger data. The Supabase Auth user's UUID is the canonical
CampusPay `user_id`; the backend stores that same ID in Neon `user.user_id`.

Students may create a CampusPay account only by claiming an unclaimed roster
entry. The full name displayed during onboarding comes from the roster. The
student supplies an email address, password, and phone number. CampusPay assigns
the role and department; the client must not choose them.

For reliable recovery across Supabase and Neon, the implementation uses a
durable provisioning record keyed by normalized matric number. Retrying the
same claim resumes that record and must not create a second identity. See
[Section 11](#11-current-code-vs-decided-contract).

## 2. Why the data is split

Supabase Auth and Neon are separate systems with different responsibilities.
They do not share a transaction.

| Information | Authority | Notes |
| --- | --- | --- |
| Email used for authentication | Supabase Auth | The backend also keeps the profile email in Neon for CampusPay use. |
| Password | Supabase Auth | Supabase stores the credential securely; CampusPay never stores or logs the submitted password. |
| Access and refresh token lifecycle | Supabase Auth | Tokens are returned to the client and used to continue or refresh a session. They are not Neon profile fields. |
| Matric number and roster full name | Neon | The roster is the authority for the student's eligibility and name at claim time. |
| CampusPay `user_id` | Shared identifier | The Supabase Auth subject (`sub`) is copied to Neon `user.user_id`. |
| Role, department, phone, KYC state | Neon | These are application profile and authorization data, not authority from editable client metadata. |
| Wallet, DVA mapping, products, orders, ledger | Neon | Financial and product state belongs to CampusPay. Provider-specific DVA references are mapped to a CampusPay user here. |

Supabase's `auth.users` table contains identity data. Session tokens are issued
by Supabase Auth and handled by the client session; do not describe them as
columns stored on the Neon user row or as CampusPay-minted tokens.

## 3. Trust boundaries and security rules

1. **The client is untrusted.** A matric number, department code, role, user ID,
   and display name submitted by the client are inputs, not proof of identity
   or authorization.
2. **The roster grants eligibility.** A claim is valid only when the matric
   number belongs to the selected department's roster and has not already been
   claimed.
3. **The database owns roles.** The backend gets the caller's `sub` from the
   verified Supabase token. Any privileged application action must check the
   corresponding Neon user and role. JWT `user_metadata` is not an
   authorization source.
4. **The service-role key stays on the backend.** Only server code may call
   Supabase Auth Admin endpoints. Never place `SUPABASE_SERVICE_ROLE_KEY` or
   `SUPABASE_JWT_SECRET` in the frontend bundle.
5. **The browser receives a real Supabase session.** The backend forwards the
   session returned by Supabase Auth. It does not sign a replacement token.
6. **Passwords are transient.** They are sent over HTTPS to the claim/login
   endpoint and onward to Supabase Auth. They must not be logged, persisted in
   Neon, or included in provisioning recovery records.
7. **All environments are isolated.** A staging frontend must use the staging
   API and staging Supabase project; local development uses its own credentials.

The backend verifies the JWT signature and standard Supabase claims (`iss`,
`aud`, expiry, subject, and authenticated role). For asymmetric Supabase JWT
signing, it obtains the verification key from the project's JWKS endpoint. A
legacy HS256 project requires the dedicated Supabase JWT secret. The general
CampusPay `SECRET_KEY` must never be used as a fallback for Supabase tokens.

## 4. End-to-end onboarding flow

### Phase A — Operator bootstraps a representative

1. A trusted operator calls `POST /api/auth/bootstrap-rep` with the rep's
   matric number, full name, email, password, and department, plus
   `X-Admin-Secret`.
2. The backend validates that the bootstrap secret is configured and matches.
3. The backend creates the Supabase Auth identity using the server-only Admin
   API. The returned Auth UUID becomes the rep's CampusPay `user_id`.
4. In one Neon transaction, the backend creates the rep profile, zero-balance
   wallet, department roster row, and marks the rep's roster row claimed.
5. The backend signs in through Supabase Auth and returns the Supabase session
   plus CampusPay profile fields.

The bootstrap secret is for trusted operator tooling only. It is not a normal
frontend account-creation API.

### Phase B — Rep uploads the departmental roster

1. The rep signs in and sends their access token as
   `Authorization: Bearer <access_token>`.
2. The frontend calls `POST /api/auth/upload-roster` with a department code and
   rows containing `matric_number` and `full_name`.
3. The backend verifies the token, resolves the caller's Neon profile, and
   permits a Rep or Admin role.
4. The backend upserts each row in Neon `roster`: existing matric numbers have
   their full name updated; new entries start with `is_claimed = false`.

**Department-scope requirement:** A rep can upload only the roster for their
assigned department. An Admin can upload for another department. The backend
enforces this regardless of what departments the frontend displays.

### Phase C — Student looks up the roster entry

1. The student selects a department and enters a matric number.
2. The frontend calls `POST /api/auth/lookup-matric` with
   `{ "matric_number": "...", "department_code": "..." }`.
3. The endpoint is rate-limited and checks the Neon department and roster.
4. A found result contains the normalized matric number, roster full name,
   department details, and `is_claimed`.
5. The frontend displays the roster name and allows onboarding only when
   `found` is true and `is_claimed` is false. A claimed roster entry should
   direct the student to login.

Lookup is a convenience step, not a reservation. The claim endpoint repeats
all eligibility checks; a client must not rely on an earlier lookup result.

### Phase D — Student claims the account

The frontend calls `POST /api/auth/claim` with:

```json
{
  "matric_number": "DS123456",
  "department_code": "DS-101",
  "email": "student@example.edu",
  "password": "the-password-chosen-by-the-student",
  "phone": "+2348012345678",
  "dva_consent": true
}
```

`phone` is required because Paystack requires a customer phone number for DVA
assignment. `dva_consent` must be explicitly `true`. The frontend must display
the `dva-v1` consent text before submitting the claim:

> I agree that CampusPay may share my name, email address, and phone number
> with Paystack to create a dedicated virtual account for me. I understand
> that transfers to this account are processed by Paystack and credited to my
> CampusPay wallet.

The backend records the consent flag, timestamp, and version on the durable
provisioning record. It rejects a claim without consent. Retrying a claim must
use the same details and consent value.

The intended backend workflow is:

1. Normalize matric number and department code to uppercase, email to
   lowercase, and phone to a consistent trimmed value. Require a roster name
   with at least two tokens.
2. Load and lock the department roster row. Reject an unknown department,
   missing matric number, or already-claimed entry.
3. Check for conflicting CampusPay matric number, email, and phone values.
4. Reserve a durable provisioning record keyed by normalized matric number.
   This record stores profile details and provisioning state, never a password.
5. Create the Supabase Auth identity through the Admin API. Tag it with a
   server-generated `campuspay_provisioning_id` correlation value, as well as
   matric number and role metadata for support/recovery. Role authorization
   still comes from Neon.
6. Save the returned Auth UUID and provisioning state in Neon.
7. In a Neon transaction, create `user` with `user_id = auth_user_id`, create a
   zero-balance wallet, mark the roster row claimed, and mark provisioning
   complete. The name and department come from the roster/Neon, not the client.
8. Create or reuse the CampusPay account row with `dva_status = pending` and a
   durable `assignment_queued` marker. This records work to be done without
   waiting for Paystack.
9. Ask Supabase Auth to sign in with the submitted email and password. Return
   the resulting Supabase session and CampusPay profile fields, including
   `dva_status = pending` and null bank details while assignment is underway.
10. After the HTTP response is sent, a FastAPI background task opens its own
    database session, claims the queued marker, then submits the Paystack DVA
    assignment. Paystack's assignment webhook fills in the bank details and
    changes the status to `assigned`.

The same asynchronous DVA setup applies to the protected rep-bootstrap flow.
The account row and queue marker are committed before the task runs, so a
process restart before task execution does not lose the work. The claim and
bootstrap responses are not held open while Paystack responds.

The queued marker is cleared and committed before the Paystack request begins.
If the process dies after that boundary, the provider may have accepted the
request; CampusPay must not automatically submit a duplicate. The account stays
pending for a webhook or operator reconciliation. Only work still marked
`assignment_queued` is safe for automatic retry. Backend login endpoints
schedule any remaining queued work for that user on a later sign-in.

The successful response contains the Supabase session fields (including
`access_token` and `refresh_token`) and CampusPay data such as `user_id`, role,
full name, matric number, and starting `balance_kobo: 0`.

### Paystack customer name mapping

The roster keeps one display name. For a Paystack DVA assignment, the backend
maps it using the roster convention `first [middle ...] last`: the first token
becomes `first_name`, the final token becomes `last_name`, and any tokens in
between become optional `middle_name`. For example, `Sanusi Ibrahim` maps to
`first_name=Sanusi`, `last_name=Ibrahim`; `Sanusi Abdul Rahman Ibrahim` maps to
`first_name=Sanusi`, `middle_name=Abdul Rahman`, `last_name=Ibrahim`.

The server-side Paystack assignment body uses `email`, `first_name`, optional
`middle_name`, `last_name`, `phone`, `country=NG`, and a configured
`preferred_bank`. Frontend clients must not call Paystack directly or send
provider credentials. DVA assignment is asynchronous; the API response reports
`pending` until the provider webhook confirms assignment.

### Phase E — Subsequent authenticated API calls

1. The frontend keeps the Supabase session using the Supabase client SDK's
   session handling. It must replace both tokens when a refresh succeeds.
2. Protected API requests include `Authorization: Bearer <access_token>`.
3. FastAPI verifies the token and takes its `sub` as the canonical user ID.
4. The relevant application service/repository loads the CampusPay profile
   from Neon when it needs profile data, role, department, or wallet state.
5. When the access token expires, the frontend calls
   `POST /api/auth/refresh` with the current refresh token. The backend asks
   Supabase Auth for a new session and returns it. The frontend replaces the
   old token pair.
6. On logout, the frontend calls `POST /api/auth/logout` with the bearer token;
   the backend asks Supabase Auth to revoke the session.

Do not decode a JWT in the browser and trust its role claim. The access token
proves the Supabase identity; CampusPay's database determines application
permissions.

## 5. Durable recovery across Supabase and Neon

Supabase Auth and Neon cannot participate in one atomic transaction. A durable
provisioning record and correlation ID make the multi-system operation
recoverable:

| Failure point | Expected recovery |
| --- | --- |
| Before provisioning reservation | Student retries the claim normally. |
| After reservation, before Auth creation | Retry uses the same reservation and attempts Auth creation. |
| Supabase created Auth user but backend lost the response | Retry searches for the exact `campuspay_provisioning_id`, validates email/matric metadata, and links the existing Auth user. It must not create a second identity. |
| Auth UUID saved, Neon profile transaction incomplete | Retry or the protected reconciliation job resumes creation of profile, wallet, and roster claim. |
| Supabase sign-in fails after Neon profile is complete | Keep the completed account. Student uses login or password-reset recovery; do not roll back a valid profile. |
| Identity/profile mismatch | Stop automatic retry and mark for operator review. Never guess which account to merge. |

An operator-only reconciliation operation may scan incomplete provisioning
records, match tagged Auth users, complete safe local work, and report failures.
Orphan deletion must be limited to explicitly tagged identities with no
provisioning record, no CampusPay profile, and a configured age/grace period.
The reconciliation endpoint must be protected by a server-side operator
credential and must return a report. Passwords are never part of this process.

## 6. Login, refresh, and session APIs

| Endpoint | Purpose | Client behavior |
| --- | --- | --- |
| `GET /api/auth/departments` | Populate the department picker; supports ETag caching. | Cache according to response headers and send `If-None-Match` when available. |
| `POST /api/auth/lookup-matric` | Check roster eligibility and return roster name. | Treat this as preliminary; `/claim` validates again. |
| `POST /api/auth/claim` | Student roster claim and initial Supabase session. | Submit only after student confirms the roster name and provides credentials. |
| `POST /api/auth/login-matric` | Resolve matric number to email in Neon, then sign in through Supabase. | Send matric number and password; use returned Supabase tokens. |
| `POST /api/auth/login` | Supabase email/password sign-in. | Use if the UI supports email login; response is the Supabase session. |
| `POST /api/auth/refresh` | Refresh Supabase session. | Replace stored access and refresh tokens with returned values. |
| `POST /api/auth/logout` | Revoke current Supabase session. | Send bearer access token, then clear local session. |
| `POST /api/auth/upload-roster` | Rep/Admin roster maintenance. | Send bearer token and department roster. |

Request/response schemas are defined in `app/schemas/auth.py`; route mappings
are in `app/api/auth.py`. Treat OpenAPI on the deployed environment as the
wire-level contract and coordinate changes through `campuspay-api-contracts`.

## 7. Email confirmation and KYC

The current Supabase Admin create call sets `email_confirm: true`, so the
student does not complete a separate email OTP step during claim. This is a
backend behavior that should be revisited if email ownership verification is
required before account activation. Do not build an OTP screen unless that
policy and API flow are changed together.

NIN/BVN verification is not part of roster lookup or the password claim in the
current flow. KYC can be implemented as a separate onboarding step. Raw NIN or
BVN values must not be stored in Neon; store provider reference/status and
verification timestamp according to the product context.

Paystack's current Nigerian DVA customer-validation flow does not document a
NIN-only validation option. For merchants in its specified categories
(Betting, Financial services, and General services), Paystack requires
customer identity validation using BVN and a linked bank account. The CampusPay
Paystack dashboard currently shows the category `Digital services` → `Web
development and programming`, which is not in that list. Based on the current
category, student NIN/BVN collection is not required for DVA assignment. If
the category changes, re-check Paystack's requirements. Standard DVA
assignment still needs the customer's email, first name, last name, and phone;
the current account-claim flow records DVA consent but does not yet call
Paystack to create the account.

## 8. DVA provisioning boundary

Creating the Neon wallet does **not** create a dedicated virtual account. The
current claim flow has no Paystack DVA creation call. DVA provisioning belongs
to a payment-provider application service and needs its own provider reference,
status, retries, and reconciliation behavior. The student DVA is for funding
the student's CampusPay wallet. A rep DVA receives approved purchase proceeds
under the product flow; its details are not shown to the student.

Until that payment-provider step is implemented, the frontend must not claim
that a DVA has been assigned merely because claim succeeded or a wallet exists.
The authentication provisioning status should not be interpreted as proof of
DVA readiness.

## 9. Frontend implementation contract

- Use the returned `access_token` as the bearer token for CampusPay API calls.
- Let the Supabase client SDK manage session persistence and refresh behavior;
  do not implement a second independent refresh-token store.
- Persist the latest access and refresh token pair after claim, login, and
  refresh. On refresh failure, clear the local session and ask the student to
  sign in again.
- Use `user_id`, role, and profile values returned by the API for display, but
  do not use client-side role checks as an authorization boundary.
- Do not call generic registration or profile-sync endpoints for student
  onboarding. Roster claim is the intended student account creation flow.
- Do not send `SUPABASE_SERVICE_ROLE_KEY`, `SUPABASE_JWT_SECRET`,
  `ADMIN_BOOTSTRAP_SECRET`, or database credentials from the browser.
- Never log passwords, access tokens, refresh tokens, or secret headers.
- If a claim request times out, retry with the same matric number and account
  details. Do not automatically switch to generic registration.

## 10. Failure and response handling

The backend maps validation and provider errors to HTTP responses, but exact
response details can evolve with the API contract. The frontend should:

- show roster-not-found, already-claimed, duplicate email/phone, and invalid
  credential errors as user-correctable messages;
- treat rate-limit responses as a cooldown, not as a reason to retry rapidly;
- treat Supabase/provider or server errors as potentially transient;
- after a claim timeout, retry the same claim or offer login if the student may
  already have completed onboarding; and
- never assume a timeout means the server did nothing.

## 11. Current code vs decided contract

This section describes what the current backend implements and what still
needs deployment and integration validation.

| Area | Current backend implementation | Remaining validation |
| --- | --- | --- |
| Student roster claim | Reserves a durable Neon provisioning row, creates or recovers a tagged Supabase identity, then creates the Neon user/wallet and claims the roster row. | Exercise duplicate and timeout recovery against the isolated staging Supabase project. |
| Failure handling | Retrying the same matric and profile resumes setup; changed details are rejected. Reconciliation can complete matching records and flag mismatches. | Exercise interrupted claims and reconciliation; review operational alerting before production. |
| Auth metadata | Stores matric, role hint, and a server-generated provisioning correlation ID in Supabase `user_metadata`. | Authorization still comes from the Neon profile, never this editable metadata. |
| Token verification | Validates Supabase signature, issuer, audience, expiry, subject, and authenticated role. Supports asymmetric JWKS and legacy HS256. | The dependency returns identity claims; it does not itself query Neon. Services needing role/profile must load Neon data. |
| Roster lookup | Returns `found`, full name, department, and `is_claimed`; it does not reserve the row. Its rate limiter is in-memory and IP-based, so it is not shared across multiple workers. | Frontend uses it for display only; claim repeats eligibility checks. Add a shared limiter before production scale. |
| Rep roster authorization | Rep uploads are restricted to their assigned department; Admin can upload across departments. | Exercise allowed and denied cases in backend tests. |
| Generic `/register` and `/sync` | Removed from the API and request schemas. | Student account creation must use roster claim. |
| Concurrent claims | Unique matric/email constraints and row locks protect the provisioning record and roster claim. | Verify concurrent requests against PostgreSQL. |
| Email confirmation | Supabase Admin creation sets `email_confirm: true`. | Student does not receive an OTP in this flow today; change both backend and frontend if confirmation becomes required. |
| DVA | Claim and rep bootstrap persist a pending account plus a queue marker, return the session without waiting for Paystack, then submit DVA assignment in a background task. Backend login routes schedule still-queued work; provider webhooks update assignment details. | Verify the claim response timing and webhook completion on staging. Test restart recovery for queued work and operator reconciliation for requests with unknown provider outcomes. |

Coordinate the removed endpoints and reconciliation route with the frontend
developer and the `campuspay-api-contracts` repository before deployment.

## 12. Consequences

### Benefits

- Supabase owns password security, session issuance, refresh, and logout.
- Neon remains authoritative for CampusPay roles and product-specific data.
- A shared Auth UUID makes provider identity and CampusPay profile lookup
  deterministic.
- Roster-derived names and eligibility prevent arbitrary student registration
  when the roster-only contract is enforced.
- Durable provisioning gives a defined recovery path for operations spanning
  Supabase and Neon.

### Costs and limitations

- Onboarding depends on both Supabase Auth and Neon being available.
- A multi-system operation needs explicit retry and reconciliation; a single
  database rollback cannot make the whole operation atomic.
- Frontend session handling must correctly replace refreshed token pairs.
- The backend implementation is on `staging`; claim/bootstrap DVA work is now
  asynchronous. Validate background task execution, webhook completion, and
  recovery against isolated staging services before relying on it in production.

## 13. Acceptance checks

Before calling the authentication flow complete:

1. Rep roster upload is authorized by the Neon role and restricted to the rep's
   department (Admin may be cross-department).
2. Roster claim uses a durable unique provisioning record and a locked or
   otherwise concurrency-safe roster claim.
3. Retrying an interrupted claim links the original Auth identity and does not
   create a duplicate Supabase user, Neon user, wallet, or roster claim.
4. Passwords and session tokens never appear in Neon provisioning records or
   application logs.
5. `/register` and `/sync` cannot bypass roster eligibility for student account
   creation.
6. Invalid/expired/wrong-project Supabase JWTs are rejected; roles are resolved
   from Neon for authorization.
7. Frontend claim/login/refresh/logout behavior is tested against the staging
   API and staging Supabase project.
8. DVA provisioning has its own state and is not inferred from wallet creation;
   claims return `pending` while the provider assignment is underway.
