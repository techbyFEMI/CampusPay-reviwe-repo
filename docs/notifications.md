# CampusPay browser push notifications

## Delivery model

CampusPay saves every notification in PostgreSQL as part of the business
transaction that caused it. A database-backed push-delivery queue fans each
notification out to browser subscriptions and retries temporary delivery
failures. The in-app notification list remains the source of truth if a browser
push is delayed, unavailable, or disabled.

Push subscriptions are created by an authenticated browser and remain linked to
that account after logout so the user can receive pushes while the app is
closed. Registering the same browser subscription under another signed-in
account transfers its ownership to the new account. A user can explicitly
remove a device subscription. Do not automatically remove it on ordinary
logout. Re-associating a subscription cancels its queued pushes for the previous
account; in-flight push previews contain no monetary or account details.

Push previews omit monetary amounts and account details. The notification API
returns the full event data after authentication. Push endpoints and encryption
keys are sensitive; never log them or return them from the API.

## Initial events

| Event | Recipients | Creation point |
| --- | --- | --- |
| `wallet.funded` | Student | Verified Paystack funding webhook after ledger and wallet update |
| `order.paid` | Student and the product's rep | Order payment and ledger commit |
| `cashback.credited` | Student | Cashback is actually posted; omitted when cashback is disabled |
| `order.delivered` | Student | Rep's delivery scan is accepted and committed |
| `payout.submitted` | Rep | Provider accepts the payout initiation |
| `payout.completed` / `payout.failed` | Rep | Provider confirms the terminal payout outcome or the request is rejected |
| `dva.ready` | Account owner | Verified DVA assignment webhook |

## API

All routes below require the normal CampusPay bearer access token.

- `GET /api/notifications?limit=50&offset=0` returns the user's page, total,
  and unread count.
- `POST /api/notifications/{notification_id}/read` marks one of the caller's
  notifications read. Another user's notification returns 404.
- `POST /api/notifications/read-all` marks the caller's unread notifications
  read.
- `GET /api/notifications/push-config` returns whether push is configured and
  the public VAPID key.
- `PUT /api/notifications/subscriptions` registers or refreshes the browser's
  `PushSubscription` for the authenticated account.
- `DELETE /api/notifications/subscriptions/{subscription_id}` disables that
  subscription for the caller.

The notification response includes `notification_id`, `event_type`, `title`,
`body`, `data`, `created_at`, and `read_at`. Event-specific values such as
`order_id`, `product_id`, and `amount_kobo` are in `data`; monetary values are
always integer kobo.

## Frontend integration

1. Request permission after an explicit user action, not automatically at page
   load. Register the frontend service worker over HTTPS.
2. Fetch `/api/notifications/push-config`; when enabled, pass `public_key` as
   `applicationServerKey` to `registration.pushManager.subscribe()` with
   `userVisibleOnly: true`.
3. Send `subscription.toJSON()` to the authenticated `PUT
   /api/notifications/subscriptions` endpoint. Keep the returned
   `subscription_id` to support explicit unsubscribe.
4. In the service worker's `push` handler, display the message with
   `showNotification()`. Use the provided `tag` to replace duplicate previews.
   On notification click, validate `target_path` as a same-origin app path,
   open/focus the app, and fetch the notification inbox for current details.
5. On app startup, load the notification list and unread count. This recovers
   events regardless of push delivery. On account switch, register the current
   subscription again so the backend re-associates it; do not expose old
   account data in push previews.

CampusPay does not currently expose SSE. SSE would be a separate foreground
stream for an open page; browser push is what allows a service worker to show a
notification while the app is closed.

## Deployment configuration

Generate one VAPID key pair for the CampusPay frontend origin. Set
`WEB_PUSH_VAPID_PUBLIC_KEY` in the frontend configuration and backend deployment
variables, and set `WEB_PUSH_VAPID_PRIVATE_KEY` only in the backend secret
store. Set `WEB_PUSH_VAPID_SUBJECT` to a monitored `mailto:` contact or an
HTTPS support URL. Never commit the private key. If VAPID keys are absent, the
API reports push as disabled and the delivery worker does not start; persisted
notifications continue to work.

For local generation, the frontend team can use the `web-push` CLI's
`generate-vapid-keys` command and share only the public key with the frontend.
