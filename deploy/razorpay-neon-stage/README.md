# GHOSTCAP Razorpay — Neon-backed staging observer

This isolated staging service offers three ways to observe Razorpay account
activity without dispatching payments or refunds:

1. **Dashboard CSV import:** import official Payments and Refunds report
   exports; this does not require API keys or webhook registration.
2. **Read-only Test Mode API polling:** optional authenticated GET-only API
   polling and pending-refund refresh.
3. **Signed webhook inbox:** optional provider push notifications.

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
- CSV-derived observations are marked `dashboard_csv`; API-derived
  observations are marked `api`.
- The API poller accepts only Test Mode API key IDs beginning with
  `rzp_test_`. Its HTTP client exposes GET only.
- Neither the CSV importer nor the API poller creates refunds, captures
  payments, changes GHOSTCAP orders, or finalizes an order/outbox record.
- The webhook receiver verifies raw-body HMAC-SHA256 and quarantines refunds
  that cannot be bound to an authoritative order/outbox.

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

- `RAZORPAY_API_KEY_ID`: Test Mode key ID; must start with `rzp_test_`.
- `RAZORPAY_API_KEY_SECRET`: matching Test Mode API secret.
- `RAZORPAY_API_POLL_INTERVAL_SECONDS`: defaults to `300` (five minutes);
  allowed range 30–3600 seconds.
- `RAZORPAY_API_LOOKBACK_DAYS`: defaults to `30`; allowed range 1–90.
- `RAZORPAY_API_MAX_PAGES`: defaults to `100`.
- `RAZORPAY_API_MAX_PENDING_REFRESH_PER_RUN`: defaults to `100`.
- Set `RAZORPAY_API_POLLING_DISABLED=true` to keep API polling off.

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

When valid Test Mode credentials are present, the service:

1. Reads the previous successful poll time from Neon with a one-hour overlap
   (or the 30-day initial lookback on the first run).
2. Calls `GET /v1/payments` and `GET /v1/refunds` using pagination.
3. Upserts minimal observations into `ghostcap_razorpay_api_observations`.
4. Refreshes known pending refunds through `GET /v1/refunds/{refund_id}`.
5. Advances the cursor only after every page and refresh succeeds.

Without credentials, the service remains healthy and reports
`blocked_missing_api_credentials`. It refuses live-mode keys.

## Storage and health

- `ghostcap_razorpay_api_observations`: latest minimised provider observation;
  includes source provenance (`api` or `dashboard_csv`).
- `ghostcap_razorpay_api_poll_state`: API poll time and counts.
- `ghostcap_razorpay_csv_import_state`: token digest and one-time consumption
  state; the token itself is not stored.
- `ghostcap_razorpay_csv_import_batches`: report hashes, row counts and import
  time, never the raw report.
- `ghostcap_razorpay_staging_events`: signed webhook metadata and quarantine
  outcomes.

`GET /healthz` checks Neon connectivity and reports the API poller status.
`GET /` reports the available CSV import route and whether its one-time
configuration is present.

## Optional webhook push path

`POST https://<your-render-host>/webhooks/razorpay`

When Dashboard webhook configuration is available, subscribe to
`refund.processed` and `refund.failed` and set the corresponding webhook
secret in Render. This is optional for CSV imports and API polling.

## Tests

CI covers signed webhook intake, API polling guards and pagination, CSV field
validation, PII exclusion, source provenance, and the one-time import
authorization gate. Tests use synthetic fixtures; they do not call Razorpay
or initiate refunds.

**Not production refund processing.** Production use requires a separately
reviewed integration with GHOSTCAP's authoritative order/outbox service,
tenant/order/payment/amount/currency/receipt binding, atomic finalization
safeguards and operational monitoring.
