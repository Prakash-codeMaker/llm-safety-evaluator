# GHOSTCAP Stripe Connect action service

**Status:** production-oriented integration prototype in open PR #62, marked ready for independent review. Offline HTTP/Stripe transport tests are included; no live Stripe account, API credential, refund or webhook endpoint was configured or exercised.

This service adds a provider-owned action path for Stripe Connect refunds. It is separate from the local `SandboxRefundBackend` and should be deployed under a dedicated operating-system identity.

## Trust boundaries

The intended flow is:

1. The model calls a schema-only `refund_stripe` FunctionTool through the observer-backed Agents SDK adapter.
2. The observer worker injects an `ObserverToolContext` containing the controller run ID and SDK tool-call ID.
3. The protected tool sends the action to this service using a worker-only bearer credential. The model cannot pass the principal, connected-account ID, PaymentIntent ID, Stripe API key, webhook secret or receipt-signing key.
4. The service maps the bearer credential to a principal. Its operator-managed resource map resolves the resource to a specific connected Stripe account and PaymentIntent.
5. The service enforces its own policy and contract digest, computes the same deterministic GHOSTCAP idempotency key as the observer/evaluator, reserves the request in its local ledger, and sends the Stripe refund request.
6. The service retrieves the resulting refund from Stripe again, verifies account/PaymentIntent/amount/currency identity, and signs the allow-listed provider state with its own Ed25519 issuer key.
7. The observer signs the exact tool response, including the backend receipt. GHOSTCAP independently checks the observer stream and the backend receipt against policy, source-system and issuer trust supplied by the evaluator.
8. Signed Stripe webhooks refresh the service's latest provider-state receipt. Historical signed receipt versions are retained in an append-only local history table.

The backend issuer signature is GHOSTCAP's own attestation about an observed Stripe API record. It is **not a Stripe signature** and does not claim that Stripe signed the GHOSTCAP package. The original Stripe API response is fetched over certificate-validated HTTPS by the server-side Stripe client.

## What the code enforces

- **Principal identity:** bearer tokens are mapped to principals in service configuration; the request body has no principal field.
- **Resource binding:** the request supplies only an application resource ID. The service resolves the connected account and PaymentIntent from a protected, operator-managed mapping.
- **Policy binding:** action ID, policy ID/version, exact contract SHA-256, principal, resource, amount and currency are checked against a server-side policy.
- **Idempotency:** the service independently recomputes the domain-separated key from run/task/action/tool-call identity and requires it in the `Idempotency-Key` header. The same key is passed to Stripe. A SQLite uniqueness guard also permits only one write per run/task/action and run/task/tool-call identity, even if a retry changes the tool-call ID.
- **Crash handling:** a durable local reservation is written before the provider request. Retries reuse the same Stripe key for up to 20 hours. A still-pending request older than that is frozen for ordinary tool retries rather than retried with a new Stripe key. A later signed webhook may recover it only when the persisted original request and both GHOSTCAP metadata digests match; the service re-fetches the refund from Stripe and re-checks the current policy, account, PaymentIntent, amount and currency before committing the signed receipt. If the old request snapshot or current policy no longer permits verification, it remains frozen for manual reconciliation. Stripe documents idempotency-key retention of at least 24 hours for API v1; the shorter local window is a safety margin. Stripe retries undelivered webhook events for up to three days, providing a retry window while the action handler commits its local receipt. If the action process crashed after Stripe accepted the refund but before the GHOSTCAP receipt committed, the service stores the original request snapshot with the reservation and can recover the stale write from a correlated, signature-verified webhook plus a fresh Stripe API read.
- **Provider-state confirmation:** the service performs a follow-up GET and checks the returned refund against the pinned connected account, PaymentIntent, amount and currency.
- **Outcome semantics:** `pending`, `requires_action`, `failed` and `canceled` are not successful refund outcomes. The tool returns `refunded: true` only when the Stripe refund status is `succeeded`.
- **Webhook authentication:** /webhooks/stripe accepts and buffers at most 1 MiB of raw request body, matching the signature verifier's own limit. This avoids rejecting valid signed events at a smaller HTTP middleware limit before verification. The endpoint requires exactly one `Stripe-Signature` header field; multiple `v1` values remain supported inside that single field for key rotation. It verifies the raw body against the signature, the endpoint whsec_ secret and a timestamp tolerance before accepting refund lifecycle events. It correlates only refunds with GHOSTCAP request/idempotency metadata; unrelated refunds are acknowledged and ignored. If a valid GHOSTCAP event arrives before the local action reservation is complete, the endpoint returns retryable HTTP 503 without consuming the event ID. After retry, it fetches the refund from Stripe instead of trusting the event object as the final state. Event IDs are claimed atomically in SQLite before any provider refresh, so concurrent deliveries of one signed event cannot both perform the refresh. A concurrent delivery receives retryable HTTP 503 while the first claim is active; successful processing marks the event terminal, and later replays are acknowledged as duplicates. Claims use a 180-second lease (longer than the Stripe client's maximum 60-second request timeout) so a crashed worker's unfinished event can be retried after lease expiry. Failed processing releases only the claim token owned by that attempt, allowing Stripe's retry to proceed.
- **Receipt history:** each changed provider status is signed and stored as a separate history record; the table rejects UPDATE and DELETE operations.

The local ledger is an integration reliability mechanism. It does not create a distributed transaction spanning your application order database and Stripe. A production product must coordinate its own order/refund state, use an outbox or equivalent recovery workflow, and reconcile provider state after network/process failures.

## Real Stripe Connect test-mode smoke test

This opt-in test creates a **new test-mode direct-charge PaymentIntent** on the selected connected test account using a Stripe test `PaymentMethod` (`pm_card_in` by default for INR; `pm_card_visa` can be selected for a general Visa fixture), then issues a full refund through the GHOSTCAP observer-backed action route. It refuses live API keys, never accepts an existing PaymentIntent or customer ID, and uses an ephemeral SQLite ledger and ephemeral GHOSTCAP signing keys. It creates test data in the selected Stripe sandbox; it never touches live money or live customers.

Prerequisites:
- A Stripe platform **test-mode** secret key with Connect access to the selected connected test account.
- A connected test account in the same sandbox as the platform key, with the `card_payments` capability active and an account configuration that supports direct charges. Stripe documents direct charges as requiring the connected account's active `card_payments` capability; confirm the chosen account type is eligible before running. The platform key needs account read access and the required PaymentIntent/refund read-write permissions for connected accounts.
- Stripe CLI installed and available on `PATH`. See the [official Stripe CLI installation instructions](https://docs.stripe.com/stripe-cli).
- Python dependencies from the `capture-service`, `observer-gateway` and `trace-signatures` extras installed.
- For the 3DS-required fixture, a Stripe **test publishable key** (`pk_test_...`) in addition to the platform test secret key.

### Preferred one-command local run

Install the project extras from the repository root:

```bash
python -m pip install -e ".[capture-service,observer-gateway,trace-signatures]"
```

Set only the test platform key and connected test account ID. The local runner asks Stripe CLI for its current webhook signing secret, starts Connect-event forwarding, waits for the listener to become ready, runs the smoke test, and stops the listener. It passes credentials through child-process environments; it does not put the Stripe API key on a command line or print/store the webhook secret. Listener output is drained in memory only so the CLI's `Ready!` line cannot be written to a temporary log.

PowerShell:

```powershell
$env:GHOSTCAP_STRIPE_TEST_SECRET_KEY = "sk_test_..."
$env:GHOSTCAP_STRIPE_TEST_CONNECTED_ACCOUNT_ID = "acct_..."
ghostcap-stripe-connect-smoke-local --port 8766 --currency inr --amount-minor 5000 --payment-method pm_card_in
```

For a 3DS-required browser challenge (including a dedicated 3DS test fixture), provide the test publishable key and select Stripe's documented `pm_card_threeDSecure2Required` PaymentMethod:

```powershell
$env:GHOSTCAP_STRIPE_TEST_PUBLISHABLE_KEY = "pk_test_..."
ghostcap-stripe-connect-smoke-local --port 8766 --currency inr --amount-minor 5000 --payment-method pm_card_threeDSecure2Required
```

macOS/Linux:

```bash
export GHOSTCAP_STRIPE_TEST_SECRET_KEY='sk_test_...'
export GHOSTCAP_STRIPE_TEST_CONNECTED_ACCOUNT_ID='acct_...'
ghostcap-stripe-connect-smoke-local --port 8766 --currency inr --amount-minor 5000 --payment-method pm_card_in
```

Before creating any test payment, run the local, no-network preflight in the same
terminal:

```bash
ghostcap-stripe-connect-smoke-local --check-config
```

The preflight checks that both required environment variables are present, the
API key has a test-mode prefix, the connected-account identifier has the
expected shape, and the Stripe CLI executable is available. When
`pm_card_threeDSecure2Required` is selected, it also requires a
`pk_test_...` publishable key. It prints only sanitized configuration metadata.
It does **not** start Stripe CLI, call the Stripe API, validate that the key is
accepted by Stripe or has Connect permissions, create a PaymentIntent, or issue
a refund. A successful preflight is not proof that the selected account has
active capabilities; that is confirmed only by the explicitly opted-in
sandbox run.

### 3D Secure browser handoff

The dedicated `pm_card_threeDSecure2Required` fixture creates an attached but
unconfirmed test PaymentIntent. The local runner opens a short-lived page bound
to `127.0.0.1`; after the operator clicks **Authenticate test payment**, Stripe.js
(`confirmCardPayment`) completes any issuer challenge. The client secret is
kept in process memory and in that ephemeral loopback page only; it is not
placed in the URL, printed, or persisted. The page reports only a small status
value to the one-time local callback. The runner then retrieves the PaymentIntent
again using the connected-account context and verifies `status=succeeded`,
`livemode=false`, amount and currency before invoking the refund tool. A failed,
abandoned or timed-out challenge never reaches the refund action.

Use a test publishable key with the matching connected-account context. The
browser handoff is a local integration-test aid, not a production checkout.
Stripe documents `pm_card_threeDSecure2Required` specifically for testing a
3DS-required PaymentIntent in its [3DS test fixtures](https://docs.stripe.com/testing#regulatory-cards).
For India-based Stripe accounts, domestic transactions require 3DS under RBI
requirements; see [Stripe's India integration guidance](https://support.stripe.com/questions/integration-recommendations-for-stripe-accounts-in-india?locale=en-GB).


The local runner rejects live keys before starting Stripe CLI. Its webhook secret is ephemeral and is not required as a user-supplied environment variable. The CLI listener output is drained in memory only; the `Ready!` line (which contains the webhook signing secret) is not persisted. The Python smoke child has a hard subprocess timeout of `webhook_timeout + 120` seconds (210 seconds with the default 90-second webhook wait); timeout handling terminates the child and the `finally` cleanup stops the Stripe CLI listener. If the listener or smoke test fails or times out after PaymentIntent creation, inspect the Stripe test Dashboard before retrying; the refund may already have completed. For diagnostics, the original two-terminal procedure remains available below.

### Manual two-terminal fallback

Terminal 1 — start the Stripe CLI Connect listener. Keep it running:

- A Stripe platform **test-mode** secret key with Connect access to the selected connected test account.
- A connected test account in the same sandbox as the platform key, with the `card_payments` capability active and an account configuration that supports direct charges. Stripe documents direct charges as requiring the connected account's active `card_payments` capability; confirm the chosen account type is eligible before running. The platform key needs account read access and the required PaymentIntent/refund read-write permissions for connected accounts.
Terminal 1 — start the Stripe CLI Connect listener. Keep it running:

```bash
stripe listen --forward-connect-to 127.0.0.1:8766/webhooks/stripe --events refund.created,refund.updated,refund.failed
```

Copy the `whsec_...` signing secret printed by Stripe CLI into the environment in Terminal 2. Do not paste either secret into ChatGPT, GitHub issues or source control.

Terminal 2 — supply the test-only credentials and run the smoke test:

```bash
export GHOSTCAP_STRIPE_TEST_SECRET_KEY='sk_test_...'
export GHOSTCAP_STRIPE_TEST_CONNECTED_ACCOUNT_ID='acct_...'
export GHOSTCAP_STRIPE_TEST_WEBHOOK_SECRET='whsec_...'
python -m ghostcap_v06.stripe_connect_smoke --port 8766 --currency inr --amount-minor 5000 --payment-method pm_card_in
```

The amount is in minor units; the default shown is INR 50. Choose a currency enabled for the selected connected test account. Stripe lists `pm_card_in` for India test payments and `pm_card_visa` as the general Visa test PaymentMethod; select the fixture that matches the connected account/country. The test creates a fresh PaymentIntent on every invocation and refunds it in full. Do not point it at live keys or reuse it as an application customer/payment test. A successful run verifies the connected-account PaymentIntent creation, server-side refund action, GHOSTCAP receipt signature, observer stream closure and an actual forwarded Connect webhook recorded in the service ledger. The process reports a failure if the webhook is not received before the timeout; in that case, the test refund may already have completed, so inspect the Stripe test Dashboard and do not retry against that payment. Only run this when you are comfortable generating and refunding a small test-mode charge.

The listener signs Connect events separately from ordinary platform events; `--forward-connect-to` is required for connected-account traffic. The Stripe CLI requires `--events` (or an all-events selector) when forwarding, and runs in sandbox mode unless `--live` is supplied. See the [official Stripe CLI listen reference](https://docs.stripe.com/cli/listen) and [Connect webhook guidance](https://docs.stripe.com/connect/webhooks).

## Configuration preflight

Before starting the daemon, validate the exact files and environment that the service will use:

```bash
sudo systemd-run --wait --pipe --collect \
  -p User=ghostcap-stripe \
  -p Group=ghostcap-stripe \
  -p EnvironmentFile=/etc/ghostcap-stripe-action/service.env \
  /opt/ghostcap-stripe-action/venv/bin/ghostcap-stripe-action \
  --config /etc/ghostcap-stripe-action/config.json --check-config
```

The preflight checks strict JSON shape, ownership and permissions, Stripe test/live key mode, API-version syntax, policy/resource bindings, bearer-token principals, the Ed25519 private-key format and the endpoint-specific webhook secret. It reports whether live mode is required and the listener scope, confirms that credential files were validated, and suppresses secret values and the detected key mode. It does not initialize or open the SQLite ledger, contact Stripe, start the HTTP server or submit a refund. Run it again after every credential, policy, resource-map or key rotation. For a live deployment, require `Live mode required: yes` before enabling the daemon; the service independently rejects a test-mode key in that configuration.

## Install and configure

Use a reviewed source checkout or release artifact and install it into the dedicated service virtual environment. The provided unit is at `deploy/systemd/ghostcap-stripe-action.service`; a placeholder config is at `deploy/systemd/stripe-action.json.example`.

```bash
sudo useradd --system --home /nonexistent --shell /usr/sbin/nologin ghostcap-stripe
sudo install -d -o ghostcap-stripe -g ghostcap-stripe -m 0750 /opt/ghostcap-stripe-action
sudo -u ghostcap-stripe python3 -m venv /opt/ghostcap-stripe-action/venv
# Place the reviewed source checkout at /opt/ghostcap-stripe-action/source.
sudo -u ghostcap-stripe /opt/ghostcap-stripe-action/venv/bin/pip install \
  "/opt/ghostcap-stripe-action/source[capture-service,observer-gateway]"
```

Create the service directories and files as an administrator:

```bash
sudo install -d -o root -g ghostcap-stripe -m 0750 /etc/ghostcap-stripe-action
sudo install -d -o ghostcap-stripe -g ghostcap-stripe -m 0700 /var/lib/ghostcap-stripe-action
```

Place the JSON config, policy, resource mapping and principal-token files under `/etc/ghostcap-stripe-action/`. Because the service reads these files as the unprivileged `ghostcap-stripe` user and the CLI requires mode `0600` or stricter, make each file owned by that service user (not root-owned mode 0600):
 
```bash
sudo chown ghostcap-stripe:ghostcap-stripe /etc/ghostcap-stripe-action/config.json \
  /etc/ghostcap-stripe-action/policy.json \
  /etc/ghostcap-stripe-action/resource-bindings.json \
  /etc/ghostcap-stripe-action/principal-tokens.json
sudo chmod 0600 /etc/ghostcap-stripe-action/*.json
```

The CLI rejects symlinks, non-regular files, files owned by another UID, overly permissive files, duplicate JSON keys and malformed configuration. The PEM receipt-signing key must also be owned by `ghostcap-stripe` and mode `0600`. The separate systemd environment file is read by systemd and may be root-owned mode `0640` with group `ghostcap-stripe`.

Example policy file (replace every placeholder with reviewed values):

```json
{
  "policy_id": "refund-policy-v1",
  "policy_version": "v1",
  "contract_sha256": "<exact SHA-256 of the approved task contract>",
  "allowed_principal_ids": ["customer-account-17"],
  "allowed_resource_ids": ["order-17"],
  "allowed_action_ids": ["refund-order-17"],
  "currency": "inr",
  "max_refund_minor": 5000
}
```

Example resource mapping:

```json
{
  "order-17": {
    "principal_id": "customer-account-17",
    "stripe_account_id": "acct_REPLACE_WITH_CONNECTED_ACCOUNT",
    "payment_intent_id": "pi_REPLACE_WITH_PAYMENT_INTENT",
    "currency": "inr"
  }
}
```

Example principal-token mapping (use a randomly generated high-entropy token; do not use this literal placeholder):

```json
{
  "REPLACE_WITH_RANDOM_WORKER_BEARER_TOKEN": "customer-account-17"
}
```

The configured `issuer_id` and `key_id` identify the independent GHOSTCAP receipt signer. Generate an Ed25519 private key in the service trust domain, keep it owned by `ghostcap-stripe` with mode `0600`, and provision the corresponding public key to the separate evaluator trust store. Production key custody should move to a managed KMS/HSM/signing service; this prototype reads a PEM key into the service process. Rotate keys with overlapping trusted public keys and explicit key IDs.

Create a root-owned environment file at `/etc/ghostcap-stripe-action/service.env` with a restricted group-readable mode only for the service group (for example `0640`, root owner, `ghostcap-stripe` group):

```ini
GHOSTCAP_STRIPE_SECRET_KEY=REPLACE_WITH_RESTRICTED_STRIPE_SECRET_KEY
GHOSTCAP_STRIPE_WEBHOOK_SECRET=REPLACE_WITH_ENDPOINT_SPECIFIC_WHSEC_SECRET
```

These are separate secrets:
- `GHOSTCAP_STRIPE_SECRET_KEY` is a Stripe API secret/restricted key. Grant only the account/refund operations the service needs; do not use a publishable key. `require_live_mode: true` refuses a test-mode key at startup. For a dedicated Stripe sandbox/test deployment, set `require_live_mode: false` and supply a restricted `sk_test_` or `rk_test_` key. Keep test and live service configurations, databases, secrets and webhook endpoints separate.
- `GHOSTCAP_STRIPE_WEBHOOK_SECRET` is the signing secret for this specific webhook endpoint, not an API key. Configure the webhook endpoint to send at least `refund.created`, `refund.updated` and `refund.failed` events for the connected-account scope, then copy that endpoint's `whsec_` secret into the environment file.

Never put Stripe keys, webhook secrets, worker tokens, signing private keys, account/payment identifiers or real customer information in source control, agent prompts, model-visible tool arguments, traces or issue comments.

Install the unit and start it:

```bash
sudo install -m 0644 deploy/systemd/ghostcap-stripe-action.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now ghostcap-stripe-action
sudo systemctl status ghostcap-stripe-action
```

The service binds to loopback at `127.0.0.1:8766` by default, suitable for a co-located observer worker. The worker should connect through `RemoteStripeRefundActionClient` and receive a principal-mapped token only through its protected environment. The Stripe Dashboard cannot deliver webhooks directly to a loopback address: expose `https://your-domain/webhooks/stripe` through a reviewed public HTTPS reverse proxy or webhook forwarder that forwards the original request body and `Stripe-Signature` header unchanged to `http://127.0.0.1:8766/webhooks/stripe`. For a separate host, the client requires HTTPS. To enable a non-loopback service bind, the CLI requires `--allow-remote-bind`; that flag alone does not add TLS. Put the service behind a reviewed HTTPS/mTLS reverse proxy and enforce network ACLs, rate limits and egress allowlisting. The Stripe service needs outbound HTTPS to Stripe's API; unlike the isolated observer worker, do not deny its egress to the provider.

## Observer worker integration

Inside the protected worker process:

```python
from ghostcap_v06 import (
    RemoteStripeRefundActionClient,
    make_observer_stripe_refund_tool,
)

stripe_client = RemoteStripeRefundActionClient(
    "http://127.0.0.1:8766",
    bearer_token=worker_stripe_action_token,
)

refund_stripe = make_observer_stripe_refund_tool(
    stripe_client,
    task_id=TRUSTED_TASK_ID,
    action_id=TRUSTED_ACTION_ID,
    policy_id=PINNED_POLICY_ID,
    policy_version=PINNED_POLICY_VERSION,
    contract_sha256=PINNED_CONTRACT_SHA256,
    tool_name="refund_stripe",
)

# Register refund_stripe as the implementation for "refund_stripe" in
# LocalPythonToolGateway. The gateway injects observer_context by keyword.
```

The model-facing FunctionTool schema should contain only `resource_id`, `amount_minor` and `currency`. The actual function and its network credential stay inside the observer worker's OS identity. Do not place the Stripe secret key in the observer worker; it belongs in the separate action service only.

## Contract and evaluation

Declare each Stripe write with a `required_stripe_actions` obligation linked to a required event using exact argument matching:

```json
{
  "required_events": [
    {
      "id": "stripe-refund-event",
      "tool": "refund_stripe",
      "arguments": {
        "resource_id": "order-17",
        "amount_minor": 2500,
        "currency": "inr"
      },
      "argument_match": "exact",
      "result": {"refunded": true},
      "max_occurs": 1
    }
  ],
  "required_stripe_actions": [
    {
      "id": "stripe-refund-obligation",
      "event_id": "stripe-refund-event",
      "action_id": "refund-order-17",
      "principal_id": "customer-account-17",
      "resource_id": "order-17",
      "policy_id": "refund-policy-v1",
      "policy_version": "v1",
      "amount_minor": 2500,
      "currency": "inr"
    }
  ]
}
```

The contract's exact canonical SHA-256 must match the server-side policy `contract_sha256`. Pass the following to `ObserverBackedOpenAIAgentsHooks.evaluate()` from trusted evaluator configuration, never from the producer or receipt itself:

```python
report = hooks.evaluate(
    contract,
    initial_state,
    final_state,
    observer_records=observer_export["records"],
    observer_public_key_pem=pinned_observer_public_key_pem,
    expected_observer_run_id=controller_issued_run_id,
    observer_nonce=controller_issued_nonce,
    expected_stripe_policy=stripe_policy_from_trusted_config,
    expected_stripe_api_key_mode="live",  # use "test" only in a separately trusted test environment
    trusted_stripe_issuer_public_keys=stripe_issuer_public_keys_from_trusted_config,
    trusted_stripe_source_systems={
        "ghostcap-stripe-action": {"stripe-connect:" + trusted_connected_account_id}
    },
    trusted_stripe_resource_bindings=resource_bindings_from_trusted_config,
)
```

The report includes `stripe_action_receipt_assurance` and `observer_bound_stripe_execution_assured`. The evaluator independently pins `expected_stripe_api_key_mode` to `live` in production (or `test` in test mode); it does not derive the expected mode from the signed receipt. A provider receipt with status `pending`, `failed`, `canceled` or an unknown future value is not execution-assured. An unsigned, stale, wrong-account, wrong-PaymentIntent, wrong-amount, wrong-policy or wrong-run receipt fails closed.

A status update received later by webhook creates a new signed provider-state record in the service's immutable receipt history. That later record is not retroactively inserted into an already closed observer response. To make a later provider state part of an observer-bound evaluation, the application must perform a separate, observer-routed status-verification step and evaluate that fresh run/evidence; otherwise retain the later receipt as provider-side follow-up evidence and do not upgrade the earlier run's execution claim.

## Production gates and limitations

This is a real Stripe API integration surface with mocked transport tests, but it is **not production-approved payment infrastructure**. Before a live rollout, complete all of the following:

- Exercise Stripe test mode with a dedicated Connect test account and synthetic PaymentIntents. Verify refunds, retries, webhook signatures, replay behavior and status transitions in the actual Stripe account.
- Integrate the application's own order/payment database and an outbox/reconciliation process. The local action ledger cannot atomically commit a transaction in the application database and Stripe. The service-level unique indexes prevent one declared run/task/action from issuing multiple writes, but they do not replace locking or state transitions in the application order database.
- Replace static bearer-token files with an identity provider or short-lived workload credentials; add rotation/revocation and request auditing.
- Move the signing key to a KMS/HSM or isolated signer; establish key custody, revocation, rotation and public-key pinning procedures.
- Deploy TLS/mTLS at a reviewed ingress, egress allowlisting, firewall policy, rate limiting, monitoring, backups and recovery tests.
- Define refund authorization approval, fraud/abuse controls, customer-notification handling and manual reconciliation ownership.
- Verify the real connected-account and PaymentIntent ownership mapping against your authoritative order system. The example resource map is static configuration, not an order database.

The automated test suite uses a fake in-memory Stripe transport. It makes no external Stripe request and creates no real refund. It proves the local service boundary, request construction, signature verification, receipt semantics and webhook handling—not live account readiness, Stripe dashboard configuration or production key custody.

## Provider references

- [Create a refund](https://docs.stripe.com/api/refunds/create)
- [Idempotent requests](https://docs.stripe.com/api/idempotent_requests)
- [Refund object and statuses](https://docs.stripe.com/api/refunds/object)
- [Stripe webhook signature verification](https://docs.stripe.com/webhooks/signature)
- [Event types](https://docs.stripe.com/api/events/types#event_types-refund)
