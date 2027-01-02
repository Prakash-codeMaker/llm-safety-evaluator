# GHOSTCAP Razorpay — Neon-backed staging observer

This is an isolated staging service with two independent, non-dispatching ways
to observe Razorpay:

1. A signed webhook inbox for optional provider push notifications.
2. An optional, read-only Test Mode API poller that does not require a webhook
   subscription.

The service uses a dedicated Neon PostgreSQL database. It is **not** connected
to GHOSTCAP's authoritative order/outbox database and is not a refund
finalizer.

## Safety boundary

- The API poller accepts only Razorpay Test Mode key IDs beginning with
  `rzp_test_`. It rejects live-mode key IDs.
- The poller has a GET-only HTTP client. It cannot create refunds, capture
  payments, or make financial mutations.
- It reads recent payments and refunds, then refreshes previously observed
  pending refunds by refund ID.
- It stores only provider IDs, payment ID, receipt, status, amount, currency,
  timestamps, refund status, and a SHA-256 digest of those selected fields.
- It does not persist raw API responses, customer email/phone, notes, or
  arbitrary provider metadata.
- It does not update GHOSTCAP orders, mark an outbox row complete, or assert
  that a provider refund is authoritative for a local order.
- The webhook receiver separately verifies HMAC-SHA256 against the exact raw
  body and quarantines refunds that cannot be bound to an authoritative
  outbox/order.

## Deployment

- Runtime: Python
- Branch: `feat/ghostcap-razorpay-neon-render-free`
- Root Directory: `deploy/razorpay-neon-stage`
- Build Command: `pip install -r requirements.txt`
- Start Command: `uvicorn app:app --host 0.0.0.0 --port $PORT`
- Plan: Free
- Region: Singapore
- Health Check Path: `/healthz`

Required existing environment variables:

- `DATABASE_URL`: Neon connection string for the `ghostcap_webhooks`
  database and `ghostcap_app` role.
- `RAZORPAY_WEBHOOK_SECRET`: used only by the optional webhook receiver.

Optional polling environment variables:

- Polling starts automatically when the two valid Test Mode API credentials
  are present. Set `RAZORPAY_API_POLLING_DISABLED=true` only to opt out.
- `RAZORPAY_API_KEY_ID`: Test Mode API key ID; must start with `rzp_test_`.
- `RAZORPAY_API_KEY_SECRET`: matching Test Mode API secret. Store only in
  Render's protected Environment page; never commit it or paste it into chat.
- `RAZORPAY_API_POLL_INTERVAL_SECONDS`: defaults to `300` (five minutes).
  Allowed range: 30–3600 seconds.
- `RAZORPAY_API_LOOKBACK_DAYS`: defaults to `30`; allowed range 1–90.
- `RAZORPAY_API_MAX_PAGES`: defaults to `100`; Razorpay returns at most 100
  records per page.
- `RAZORPAY_API_MAX_PENDING_REFRESH_PER_RUN`: defaults to `100`.

Without API credentials, the service remains healthy but reports
`blocked_missing_api_credentials`. It also refuses a key ID that is not Test
Mode. Once valid Test Mode credentials are added in Render and the service
restarts, polling starts automatically. Set `RAZORPAY_API_POLLING_DISABLED=true`
to keep it off even when credentials are present.

## Polling algorithm

Every five minutes by default, the service:

1. Reads the previous successful poll time from Neon and applies a one-hour
   overlap (or the configured initial lookback on the first run).
2. Calls `GET /v1/payments` and `GET /v1/refunds` with `from`, `to`,
   `count=100`, and `skip` pagination.
3. Upserts minimised observations into
   `ghostcap_razorpay_api_observations`.
4. Re-fetches up to the oldest 100 known pending refunds through
   `GET /v1/refunds/{refund_id}`, so a refund created before the current
   lookback can still move from pending to processed or failed.
5. Advances the poll cursor only after every page and pending-refund refresh
   succeeds. Failures keep the previous cursor and use a bounded backoff.

The read-only observation ledger is separate from the signed webhook inbox:

- `ghostcap_razorpay_api_observations`: minimised latest snapshot by payment
  or refund ID.
- `ghostcap_razorpay_api_poll_state`: last successful poll and per-run counts.
- `ghostcap_razorpay_staging_events`: signed webhook delivery metadata and
  quarantine outcomes.

## Health and status

- `GET /` reports service identity, poller state, and that financial
  mutations are disabled.
- `GET /healthz` checks Neon connectivity and reports poller state plus the
  last successful API poll epoch.
- Poller states include `disabled`, `blocked_missing_api_credentials`,
  `blocked_requires_test_mode_key`, `starting`, `active`, and `degraded`.

## Optional webhook push path

The receiver accepts:

`POST https://<your-render-host>/webhooks/razorpay`

Configure that URL under Razorpay Test Mode webhook settings and subscribe to
`refund.processed` and `refund.failed` only when Dashboard access is
available. Set the matching webhook secret in `RAZORPAY_WEBHOOK_SECRET`.
This push path is optional when the read-only API poller is enabled.

The webhook receiver:

- bounds the streamed body to 1 MiB;
- validates HMAC-SHA256 before parsing JSON;
- rejects duplicate JSON keys;
- requires the Razorpay event ID header;
- stores metadata and a payload digest, never the raw body;
- quarantines refunds pending authoritative order/outbox binding.

## Tests

CI runs the FastAPI receiver contract tests and isolated poller tests using
synthetic responses. These tests do not use real Razorpay credentials, call
Razorpay, or initiate a refund.

**Not production refund processing.** Production use requires a separately
reviewed integration with GHOSTCAP's authoritative order/outbox service,
tenant/order/payment/amount/currency/receipt binding, finalization-race
handling, alerting, and operational controls. Do not treat this staging
observer as a substitute for that integration.
