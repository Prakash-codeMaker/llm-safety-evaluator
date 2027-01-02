# GHOSTCAP Razorpay — Neon-backed staging observer

This isolated staging service offers four ways to observe Razorpay account
activity without dispatching payments or refunds:

1. **Razorpay Technology Partner OAuth:** connect a merchant account with the
   explicit `read_only` scope; API key secrets are not required.
2. **Dashboard CSV import:** import official Payments and Refunds report
   exports; this does not require API keys or webhook registration.
3. **Read-only merchant API polling:** optional authenticated GET-only API
   polling in explicitly selected Test or Live Mode, including backfill and
   pending-refund refresh. No Technology Partner OAuth approval is required
   for this standard merchant API route.
4. **Signed webhook inbox:** optional provider push notifications.

The service uses a dedicated Neon PostgreSQL database. It is **not** connected
to GHOSTCAP's authoritative order/outbox database and is not a refund
finalizer.

## Safety boundary

- CSV import requires a short-lived, one-time bearer code configured in
  Render. The code is consumed only after a successful database transaction.
- CSV imports retain payment/refund IDs, payment binding, receipt, status,
  amount, currency, creation timestamp, and a SHA-256 digest of the imported
  report file. Customer email/phone, notes, VPA, card/bank information, and
  arbitrary provider metadata are ignored.
- Raw CSV files are not stored.
- CSV-derived observations are marked `dashboard_csv`; merchant API
  observations are marked `api`; OAuth observations are marked `oauth`;
  signed webhook observations are marked `webhook`.
- The webhook observer persists only minimised payment/refund snapshots and
  a payload digest. Customer email, phone, VPA, card/bank information, notes,
  and arbitrary provider metadata are discarded.
- Source priority is API, OAuth, webhook, then CSV. Lower-priority webhook
  events do not overwrite API/OAuth snapshots.
- The API poller requires an explicit `RAZORPAY_API_KEY_MODE` selection
  (`test` by default or `live`) and validates the matching key-ID prefix.
  Its HTTP client exposes GET only. Razorpay Basic Auth keys themselves are
  merchant credentials, not provider-issued read-only tokens; protect the
  secret as a high-privilege credential even though this service only sends
  GET requests.
- Neither the CSV importer nor the API poller creates refunds, captures
  payments, changes GHOSTCAP orders, or finalizes an order/outbox record.
- The webhook receiver verifies raw-body HMAC-SHA256 and event-ID
  idempotency. It records payment/refund observations but never finalizes a
  refund or changes an order. Refund observations are evidence only; they
  still require authoritative order/outbox binding before any business action.

## Deployment

- Runtime: Python
- Branch: `feat/ghostcap-razorpay-neon-render-free`
- Root Directory: `deploy/razorpay-neon-stage`
- Build Command: `pip install -r requirements.txt`
- Start Command: `uvicorn app:app --host 0.0.0.0 --port $PORT`
- Plan: Free
- Region: Singapore
- Health Check Path: `/healthz`

Required environment variables:

- `DATABASE_URL`: Neon connection string for `ghostcap_webhooks` and
  `ghostcap_app`.
- `RAZORPAY_WEBHOOK_SECRET`: used only by the optional webhook receiver.

Optional one-time CSV import variables:

- `RAZORPAY_CSV_IMPORT_TOKEN`: random bearer token. The import page is
  `/imports/razorpay`; submit reports to `/imports/razorpay-report`.
- `RAZORPAY_CSV_IMPORT_EXPIRES_EPOCH`: Unix timestamp after which the token
  expires. A successful import consumes the token. Changing the token and
  redeploying re-arms the one-time importer.

Optional API polling variables:

- `RAZORPAY_API_KEY_ID`: merchant key ID. Must start with `rzp_test_`
  when mode is `test`, or `rzp_live_` when mode is `live`.
- `RAZORPAY_API_KEY_SECRET`: matching merchant API secret. Store it only
  as a protected Render environment variable; never put it in source control
  or chat.
- `RAZORPAY_API_KEY_MODE`: `test` (default) or `live`. Live mode must be
  selected explicitly; a key/mode mismatch keeps polling blocked.
- `RAZORPAY_API_POLL_INTERVAL_SECONDS`: defaults to `300` (five minutes);
  allowed range 30–3600 seconds.
- `RAZORPAY_API_LOOKBACK_DAYS`: defaults to `30`; allowed range 1–90.
- `RAZORPAY_API_MAX_PAGES`: defaults to `100`.
- `RAZORPAY_API_MAX_PENDING_REFRESH_PER_RUN`: defaults to `100`.
- Set `RAZORPAY_API_POLLING_DISABLED=true` to keep API polling off.

## Razorpay OAuth — no merchant API secret required

OAuth is available only after GHOSTCAP is approved as a Razorpay Technology
Partner and an application is registered in the Razorpay Partner Dashboard.
The merchant owner must explicitly authorise the app. See Razorpay's official
OAuth documentation before enabling it.

The integration requests **only `read_only`** and uses Bearer tokens for GET
requests to the Payments and Refunds APIs. It does not request `read_write`,
and it does not create payments or refunds.

Configure these Render environment variables after the Technology Partner
application has been approved and created:

- `RAZORPAY_OAUTH_CLIENT_ID` and `RAZORPAY_OAUTH_CLIENT_SECRET`: the
  development or production client credentials from the Partner Dashboard.
- `RAZORPAY_OAUTH_REDIRECT_URI`: the exact HTTPS callback URI registered in
  the Razorpay application, for example
  `https://<your-render-host>/oauth/callback`.
- `RAZORPAY_OAUTH_ENCRYPTION_KEY`: a Fernet key generated with
  `cryptography.fernet.Fernet.generate_key()`. Keep it only in Render's
  secret environment settings; losing it makes stored OAuth tokens unreadable.
- `RAZORPAY_OAUTH_CONNECT_TOKEN`: a separate high-entropy operator code for
  protecting the start of the connection flow. Do not reuse a Razorpay password
  or API secret.
- `RAZORPAY_OAUTH_MODE`: `test` for the development client or `live` for
  the production client (defaults to `test`).

Once configured, open `/oauth/connect`, enter the operator connection code,
and continue to Razorpay. Review the consent screen and approve read-only
access. Razorpay returns an authorisation code to `/oauth/callback`; the
server validates the one-time state and exchanges the code server-side.

Access and refresh tokens are encrypted before being stored in Neon. The
service refreshes tokens server-side and polls Payments and Refunds every
five minutes by default. Access tokens are refreshed before expiry; if the
longer-lived refresh token expires or is revoked, the connection must be
authorised again. `GET /oauth/status` shows only account id, expiry metadata
and connection state; it never returns tokens.

The OAuth poller stores observations with source `oauth`. API-sourced
observations remain higher priority, and later CSV uploads cannot overwrite
existing API/OAuth observations. The connection remains strictly read-only.

Razorpay OAuth requires Technology Partner approval. GHOSTCAP cannot create
the Partner Dashboard application or grant itself access to a merchant
account. The merchant owner controls the consent step.

## Dashboard CSV import — no API key required

Razorpay's official Reports section provides Payments and Refunds CSV reports.
The Reports data schema lists the fields used by this importer:

- Payments: Payment ID, Status, Amount, Currency, Created At, Amount Refunded
  and Refund Status.
- Refunds: Refund ID, Payment ID, Receipt, Amount, Currency, Created At and
  Status.

From the Razorpay Dashboard, open **Reports**, select the Payments report and
the Refunds report for the same period, and download them in CSV format. Then:

1. Open `https://<your-render-host>/imports/razorpay`.
2. Enter the one-time import code supplied by the operator.
3. Choose the Payments CSV and Refunds CSV (one file is also accepted).
4. Submit the standard browser form. No JavaScript or API key is needed; the server reads the multipart upload and returns an import result page.

Limits: each report is at most 5 MB; the combined upload body is at most 10 MB;
each report is limited to 50,000 rows. The one-time code is consumed only if
the import transaction commits. A failed validation does not consume it.

The importer stores no raw file, PII, or arbitrary columns. It preserves an
import batch hash and row counts for audit. A report is a point-in-time
Dashboard export, not a real-time event feed, and cannot prove that a
particular refund belongs to a GHOSTCAP outbox entry unless that exact binding
exists in the authoritative order/outbox data.

## Read-only API polling

When valid Test or Live Mode credentials are present, the service:

1. Reads the previous successful poll time from Neon with a one-hour overlap
   (or the 30-day initial lookback on the first run).
2. Calls `GET /v1/payments` and `GET /v1/refunds` using pagination.
3. Upserts minimal observations into `ghostcap_razorpay_api_observations`.
4. Refreshes known pending refunds through `GET /v1/refunds/{refund_id}`.
5. Advances the cursor only after every page and refresh succeeds.

Without credentials, the service remains healthy and reports
`blocked_missing_api_credentials`. It accepts Live Mode keys only when
`RAZORPAY_API_KEY_MODE=live` is explicitly configured. The poller still
sends only GET requests and records only minimised payment/refund fields.
Generating an API key requires access to the merchant's Razorpay Dashboard.
For a Live Mode key, Razorpay may require the account's website details to be
completed first.

## Storage and health

- `ghostcap_razorpay_api_observations`: latest minimised provider observation;
  includes source provenance (`api`, `oauth`, `webhook` or
  `dashboard_csv`).
- `ghostcap_razorpay_api_poll_state`: API poll time and counts.
- `ghostcap_razorpay_csv_import_state`: token digest and one-time consumption
  state; the token itself is not stored.
- `ghostcap_razorpay_csv_import_batches`: report hashes, row counts and import
  time, never the raw report.
- `ghostcap_razorpay_staging_events`: signed webhook event ledger, event
  digests, idempotency and observation/ignore outcomes.

`GET /healthz` checks Neon connectivity and reports the API poller status.
`GET /` reports the available CSV import route and whether its one-time
configuration is present.

## Webhook-first connection — no API key or OAuth approval required

`POST https://ghostcap-events-collector.onrender.com/hooks/incoming`

The merchant-facing webhook URL is the neutral relay:
`https://ghostcap-events-collector.onrender.com/hooks/incoming`.
It forwards the unchanged request body and only the Razorpay signature and
event-ID headers to the fixed internal GHOSTCAP receiver. It does not accept
caller-supplied destinations or expose an open proxy. The relay's service
uses the same repository with start command
`uvicorn webhook_proxy:app --host 0.0.0.0 --port $PORT` and health path
`/healthz`. Deploy it as a separate Render Free web service named
`ghostcap-events-collector`, in Singapore, rooted at
`deploy/razorpay-neon-stage`; no environment secrets are needed on the relay.

The webhook receiver supports these payment events:
`payment.authorized`, `payment.captured`, `payment.failed`, and
`order.paid`; and these refund events: `refund.created`,
`refund.processed`, `refund.failed`, and `refund.speed_changed`.

To connect a merchant account, add a Live Mode webhook in the Razorpay
Dashboard at **Account & Settings → Webhooks**:

1. Set the endpoint URL to `https://ghostcap-events-collector.onrender.com/hooks/incoming`.
2. Set a new, unique webhook secret (this is not an API key or API key secret).
3. Subscribe to the eight payment/refund events listed above.
4. Save the webhook.
5. Store that exact webhook secret in the receiver service's Render environment as `RAZORPAY_WEBHOOK_SECRET`. The current receiver already has this variable set; verify that it matches the new Dashboard secret.

The endpoint validates the HMAC-SHA256 signature against the raw request
bytes before parsing JSON. It uses `x-razorpay-event-id` for duplicate
protection and stores each event and its minimised observation atomically.
The `razorpay_webhook_secret_set` health field confirms only that a secret is
present on the receiver; it cannot prove that a webhook is registered in the
merchant Dashboard or that the secret matches. `webhook_event_count` remains
zero until a valid delivery is received.
It returns 2xx for recorded and duplicate events. No payment/refund API
credentials or Technology Partner OAuth are needed for ongoing event intake.

Razorpay requires a public HTTPS endpoint and retries failed deliveries;
configure an alert email in the Dashboard. Webhooks are push-based and do
not backfill transactions from before the webhook was created. Use a report
export once for historical reconciliation if a starting balance/history is
required.

## Tests

CI covers signed webhook intake, API polling guards and pagination, OAuth
read-only scope construction, token exchange/refresh, token encryption,
Bearer GET-only requests, CSV field validation, PII exclusion, source
provenance, and the one-time import authorization gate. Tests use synthetic fixtures; they do not call Razorpay
or initiate refunds.

**Not production refund processing.** Production use requires a separately
reviewed integration with GHOSTCAP's authoritative order/outbox service,
tenant/order/payment/amount/currency/receipt binding, atomic finalization
safeguards and operational monitoring.
