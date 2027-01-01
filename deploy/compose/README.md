# GHOSTCAP separated witness + SQLite effect-service reference stack

This directory contains a **reference deployment**, not a preconfigured
customer environment. It runs the authorization witness and SQLite
system-of-record effect service in separate containers, with separate named
data volumes and private signing keys. Only the Caddy TLS gateway publishes a
host port, bound to 127.0.0.1:8443 for local validation.

The effect service example implements a tenant-scoped SQLite order refund.
Replace its order schema and callbacks with operator-owned business logic
before using it for real business actions.

## Trust and process boundaries

- authorization-witness owns its SQLite journal and Ed25519 signing key.
- sqlite-effect-service owns the business database and a different Ed25519
  signing key. It verifies the witness public key and never needs the witness
  private key or witness bearer token.
- The effect service validates OIDC bearer tokens against an HTTPS JWKS
  endpoint, exact issuer and exact audience. Principal is read from sub;
  tenant and run ID are read from the configured signed claims.
- The service containers have no published host ports. Caddy is the only
  published entry point and uses an internal development CA.
- Docker's bridge network provides container reachability. It is not a
  substitute for production network policy, workload identity or host hardening.

## Provisioning

1. Create a deployment-only secrets directory. Generate Ed25519 keys with
   your approved key-management process. Keep production private keys in a
   secret manager or HSM; do not generate production keys in a developer
   checkout or commit key material.
2. Place these files into deploy/compose/secrets:
   - witness-private-key.pem — witness Ed25519 private PEM.
   - witness-public-key.pem — matching witness public PEM.
   - witness-bearer-token — random witness service credential, at least 32
     characters.
   - effect-private-key.pem — a different Ed25519 private PEM for effect
     receipts.
   - razorpay-webhook-secret — the current webhook secret on line one; add
     previous secrets on subsequent lines only during the provider retry window.
   - policy-issuer-public-key.pem — public key that signed the policy bundle.
   - signed-policy-bundle.json — bundle signed by the independent policy
     issuer, not by the witness or effect-service key.
3. The local Compose stack runs app containers as UID/GID 10001. For
   file-backed Compose secrets, ensure these files are readable by that UID
   and not group/world-readable. On a Linux deployment host, for example:

       sudo chown 10001:10001 deploy/compose/secrets/*
       sudo chmod 0400 deploy/compose/secrets/*

   Some Compose implementations mount file-backed secrets using the source
   file's host permissions. Confirm readability inside the containers before
   first use. On Kubernetes or a cloud platform, use its native secret manager
   and workload identity instead.
4. Copy .env.example to .env in this directory and set witness IDs, effect
   database/key IDs, policy SHA-256, and OIDC issuer, audience and HTTPS JWKS
   URL. GHOSTCAP_EFFECT_POLICY_SHA256 must match the normalized policy
   snapshot in the signed bundle.
5. Configure the IdP to issue short-lived RS256 access tokens for audience
   ghostcap-effects with these claims:
   - sub: authenticated principal ID.
   - tenant_id: tenant ID.
   - ghostcap_run_id: immutable run ID for the agent execution.
   Tokens must have iss, aud, iat and exp. The resolver rejects token lifetimes
   beyond the configured maximum (300 seconds by default).
6. Ensure the signed policy rule for issue_refund permits only its intended
   arguments, pins the appropriate principal and tenant, limits amount_cents,
   and defines idempotency_argument as idempotency_key. The service pins the
   policy digest and independently verifies the witness decision.
7. Start the reference stack:

       docker compose --env-file .env -f compose.yaml up --build -d

8. The local TLS gateway listens at https://localhost:8443. Copy its local root
   certificate from the Caddy data volume and verify its fingerprint through
   a separate trusted administrative channel before installing it into the
   agent CA trust store:

       docker compose --env-file .env -f compose.yaml cp tls-gateway:/data/caddy/pki/authorities/local/root.crt ./caddy-local-root.crt

   This internal CA is for local development and controlled integration only.
   It is not a publicly trusted production CA. Replace it with your
   organization's TLS/mTLS ingress, DNS and certificate chain in production.

## Agent-side endpoints and trust pins

- Witness client base URL: https://localhost:8443/witness
- Effect client base URL: https://localhost:8443/effects
- Witness client pins witness public key, witness ID and key ID.
- Effect client pins effect-service public key, issuer ID/key ID and expected
  database ID.
- Configure AuthorizationWitnessClient with the witness bearer credential
  from the agent secret manager. Configure SQLiteEffectServiceClient with a
  token provider returning a short-lived OIDC access token for the exact
  principal, tenant, run and ghostcap-effects audience.
- Never put private effect/witness keys, SQLite data volumes or witness
  signing capability in the agent runtime.

## Razorpay refund worker

The external-effect worker is deliberately opt-in and is not started by the
default Compose stack. It is assigned the `razorpay-worker` Compose profile
because enabling it can submit real refund requests when live credentials are
mounted and eligible outbox rows exist.

Start the core reference stack without payment dispatch:

    docker compose --env-file .env -f compose.yaml up --build -d

The worker shares only the effect database volume with the effect service and
receives only two Razorpay API credential files. It does not receive the
effect signing key, witness signing key, OIDC tokens or witness bearer token.

Provision these deployment-only files in deploy/compose/secrets:
- razorpay-key-id — Razorpay API key ID.
- razorpay-key-secret — matching Razorpay API secret.

Use Razorpay Test Mode credentials first. The worker requires the files to be
readable by UID 10001 and not group/world-readable; the startup guard rejects
unsafe permissions. Do not copy live credentials into .env, logs, source
control or the agent runtime.

Only after validating the policy, order data, provider credentials and
reconciliation procedures, explicitly start the worker profile:

    docker compose --profile razorpay-worker --env-file .env -f compose.yaml up --build -d external-effect-worker

To stop dispatch while leaving the reference services available:

    docker compose --profile razorpay-worker --env-file .env -f compose.yaml stop external-effect-worker

Do not enable this profile with production credentials until a monitored
Razorpay Test Mode run has been completed and independently reviewed.

The operation uses Razorpay's normal-refund endpoint and the outbox-generated
stable ID as both the X-Refund-Idempotency header and refund receipt reference.
The worker reuses that same key and identical request body for retries. It
lists refunds for the payment and matches the exact receipt, payment ID and
amount during reconciliation. Only an exhausted provider lookup that
confirms NOT_FOUND permits resubmission. Pending refunds remain pending. Once
the provider reports processed, the local remaining balance is reduced by the
exact refund amount; the order remains `authorized` for another permitted
partial refund while a balance remains, and becomes `refunded` only when the
remaining balance reaches zero. A provider-confirmed failed refund releases
the local pending marker without debiting the order balance.

The local order record must contain a Razorpay payment ID before a refund can
be requested. The reference app queues the refund in the same SQLite
transaction as its pending marker. The separate worker submits the provider
request and then finalizes the local order idempotently. This is a real
provider adapter with a mock-tested API contract, but this repository has no
Razorpay account credentials and has not performed a live Test Mode or
production API call.

The effect service exposes the webhook endpoint at
`/webhooks/razorpay`; through the reference Caddy path it is
`https://localhost:8443/effects/webhooks/razorpay`. Configure this URL in the
Razorpay Dashboard's **Test Mode → Account & Settings → Webhooks**, subscribe
to `refund.processed` and `refund.failed`, and set the same webhook secret
in the protected file `deploy/compose/secrets/razorpay-webhook-secret`.
The file must be readable by UID 10001 and not group/world-readable. This
secret is distinct from the API key secret and is mounted only into the
effect service; it is never mounted into the dispatch worker. Store the active
webhook secret on the first line. During Razorpay secret rotation, retain up to
three previous secrets on subsequent lines so delayed retries signed with the
old secret still verify; remove each previous secret after the provider's
documented 24-hour delivery retry window has elapsed. Do not add secrets to
`.env` or commit them.

The receiver checks `X-Razorpay-Signature` using HMAC-SHA256 over the exact
raw request bytes before parsing JSON, bounds the body to 1 MiB, and requires
`x-razorpay-event-id`. It commits event deduplication, exact receipt/payment/
amount/refund binding, outbox terminal status and local order finalization in
one SQLite transaction. Duplicate deliveries are idempotent. Signed events
that cannot be tied to the stored outbox/order or conflict with a prior
terminal state are recorded as `QUARANTINED` without mutating the order; an
operator must monitor and investigate those records. Review quarantined events
using:

    SELECT event_id, event_type, refund_id, reason_code, received_at
      FROM ghostcap_razorpay_webhook_events
     WHERE outcome = 'QUARANTINED'
     ORDER BY received_at DESC;

Investigate and resolve the underlying mismatch before any manual correction
or replay. Do not mark a quarantined event as applied merely to clear it.

### Webhook-free refund reconciliation

A Razorpay Dashboard webhook subscription is **optional** for refunds initiated
through GHOSTCAP's own transactional outbox. The separate worker can use the
authenticated Refunds API as its primary status-reconciliation path:

- It queries `GET /v1/payments/{payment_id}/refunds` and paginates the result.
- It matches the exact outbox-generated receipt, payment ID, amount and
  currency before accepting a provider result.
- `processed` is success; `pending` remains pending; `failed` is a terminal
  failure; mismatched or inconclusive evidence stays unresolved.
- The worker repeats reconciliation using
  `GHOSTCAP_RAZORPAY_RECONCILIATION_DELAY_SECONDS`. The default worker loop
  checks batches every 10 seconds and schedules a pending reconciliation after
  30 seconds.

This path only reconciles refunds whose stable receipt was created by GHOSTCAP.
It does not discover unrelated refunds manually created in the Razorpay
Dashboard, and it is not a general feed of every payment-status change. Keep
the worker running and monitor its failures; polling trades webhook push
latency for periodic API calls.

For polling-only deployments, provision the two Test Mode API credential files
described above and start the `razorpay-worker` profile. No webhook URL or
event subscription needs to be created in Razorpay. The Compose effect service
still requires a local webhook-secret file at startup; generate a random
service-local value for that file and do **not** register it with Razorpay.
The webhook receiver will remain unused. Keep Test Mode credentials isolated
from production credentials.

### Optional webhook push path

The effect service also exposes the webhook endpoint at
`/webhooks/razorpay`; through the reference Caddy path it is
`https://localhost:8443/effects/webhooks/razorpay`. When Dashboard access is
available, configure this URL in the Razorpay Dashboard's **Test Mode → Account
& Settings → Webhooks**, subscribe to `refund.processed` and
`refund.failed`, and set the same webhook secret in the protected file
`deploy/compose/secrets/razorpay-webhook-secret`.
The file must be readable by UID 10001 and not group/world-readable. This
secret is distinct from the API key secret and is mounted only into the
effect service; it is never mounted into the dispatch worker. Store the active
webhook secret on the first line. During Razorpay secret rotation, retain up to
three previous secrets on subsequent lines so delayed retries signed with the
old secret still verify; remove each previous secret after the provider's
documented 24-hour delivery retry window has elapsed. Do not add secrets to
`.env` or commit them.

The receiver checks `X-Razorpay-Signature` using HMAC-SHA256 over the exact
raw request bytes before parsing JSON, bounds the body to 1 MiB, and requires
`x-razorpay-event-id`. It commits event deduplication, exact receipt/payment/
amount/refund binding, outbox terminal status and local order finalization in
one SQLite transaction. Duplicate deliveries are idempotent. Signed events
that cannot be tied to the stored outbox/order or conflict with a prior
terminal state are recorded as `QUARANTINED` without mutating the order; an
operator must monitor and investigate those records. Review quarantined events
using:

    SELECT event_id, event_type, refund_id, reason_code, received_at
      FROM ghostcap_razorpay_webhook_events
     WHERE outcome = 'QUARANTINED'
     ORDER BY received_at DESC;

Investigate and resolve the underlying mismatch before any manual correction
or replay. Do not mark a quarantined event as applied merely to clear it.

The webhook route is a low-latency notification path; the worker's Refunds API
polling remains the recovery/reconciliation path if a delivery is missed or
delayed. Razorpay recommends `refund.processed` as the final refund-status
notification; an initial pending API response is never treated as completed.
The Compose gateway in this reference stack binds only to loopback for local
development. Before receiving production webhooks, replace it with a publicly
reachable HTTPS ingress on a supported port, preserve the raw body, and apply
the documented network and TLS controls. Razorpay recommends
`refund.processed` as the final refund-status notification; an initial
pending API response is never treated as completed. The Compose gateway in
this reference stack binds only to loopback for local development. Before
receiving production webhooks, replace it with a publicly reachable HTTPS
ingress on a supported port, preserve the raw body, and apply the documented
network and TLS controls.

## Manual Razorpay Test Mode smoke check

After the PR is merged to main, GitHub Actions exposes the manual-only workflow
**GHOSTCAP Razorpay Test Mode Refund Smoke Check**. It is separate from the
Compose outbox worker and does not run in pull-request CI.

Before running it, create these repository Actions secrets using Razorpay
**Test Mode** credentials only:
- RAZORPAY_TEST_KEY_ID — must begin with rzp_test_.
- RAZORPAY_TEST_KEY_SECRET — the matching Test Mode secret.

Then open Actions, choose the smoke-check workflow and run it from main. Supply
the ID of a captured Test Mode payment, choose an amount from 1 to 5,000 paise
(INR 0.01 to Rs 50.00), and explicitly confirm the Test Mode checkbox. The
workflow rejects other branches, non-test key prefixes, invalid payment IDs
and amounts outside the fixed ceiling. Its idempotency key is stable for that
GitHub workflow run.

The script submits at most one refund POST. For a pending or ambiguous
response it only queries the same payment/refund receipt; it does not
automatically issue another POST when a lookup is delayed or inconclusive.
An unresolved outcome is not a success. Inspect the same idempotency key in
Razorpay Test Mode before deciding on any further action. Do not repeat the
workflow against the same payment using a new run ID/key.

This workflow makes one actual refund in the Razorpay Test Mode account, so
use a disposable captured test payment. It does not call the production
Razorpay API and is not a production funds test. The workflow cannot be
dispatched from this PR branch until it is merged into the trusted default
branch. No Test Mode credentials or payment IDs have been configured here.

## Example order data

The reference app creates its schema but does not seed business records. Add
orders through the system's controlled ingestion/admin path, not an
unauthenticated seed endpoint. Example row (replace the synthetic payment ID
with the ID of a Razorpay Test Mode payment whose provider status is captured):

    INSERT INTO orders
      (tenant_id, order_id, payment_id, remaining_cents, status)
    VALUES ('tenant-42', 'ORD-001', 'pay_TEST123456', 25000, 'authorized');

The reference operation accepts an exact argument set, normalized order ID,
string idempotency key, and a service-side ceiling of 5,000 minor currency
units, in addition to the signed policy's limits. Amounts use the smallest
currency sub-unit; for INR, 5,000 paise is Rs 50.00. The provider adapter
fetches the payment, requires captured status, checks currency and the
remaining unrefunded amount, and only then creates a refund. The agent
transaction commits a pending marker and outbox row; it does not debit the
order or mark it refunded. The separate worker finalizes the order only after
the provider reports processed. This sample does not move funds unless the
optional worker profile is deliberately started with configured credentials.

## Production changes required before a real rollout

- Replace the development Caddy CA with a production TLS/mTLS ingress,
  verified identity propagation and network policies.
- Use workload identity or mTLS for service-to-service authentication. The
  witness bearer file is a compatibility option, not a complete production
  identity architecture.
- Use an HSM/KMS-backed signing-key lifecycle, rotation, revocation, backups
  and disaster recovery. The library supports AWS KMS Ed25519 through a
  workload role; local PEM signing remains available for development.
- Protect and restore the two SQLite volumes independently; validate storage
  durability and the database locking model.
- Replace the sample orders adapter with the actual authoritative data model.
  For external payment APIs, use provider-native idempotency, a transactional
  outbox and independent reconciliation. This transaction cannot make a
  remote payment API call atomic.
- Complete an operator security review, penetration test and monitored pilot.

## Scope

The Compose file is intentionally local-only at the host boundary. It does
not provision an IdP, mint OIDC tokens, create production policy/signing keys,
configure customer DNS, deploy to a cloud account or certify production
readiness.


### KMS signing and external-provider outbox

The witness, signed source-context issuer, SQLite effect store and PostgreSQL
effect store accept an Ed25519Signer. The AWS KMS implementation in ghostcap_v06/signing.py uses an
immutable Ed25519 KMS key ARN, the default AWS workload credential chain and
locally verifies every returned signature. Install the aws-kms extra; grant
kms:GetPublicKey and kms:Sign on the exact key ARN. KMS RAW receipt signing is
limited to 4096 bytes; oversized receipts are rejected rather than silently
pre-hashed. The local Compose template uses file-backed PEM keys by default.
For a KMS deployment, remove those private-key file mounts and provide a
workload role; do not keep a duplicate PEM secret in the service container.

To switch the Compose witness from PEM to KMS, make these exact deployment
changes in compose.yaml:
- Remove the --private-key-file and /run/secrets/witness_private_key
  argument pair from authorization-witness.command.
- Add --kms-key-arn and the exact value of
  GHOSTCAP_AUTH_WITNESS_KMS_KEY_ARN to authorization-witness.command.
- Remove witness_private_key from the authorization-witness service's secrets
  list and remove its top-level secrets.witness_private_key definition.
- Set GHOSTCAP_AUTH_WITNESS_KEY_ID to exactly the same immutable KMS key ARN,
  set GHOSTCAP_AUTH_WITNESS_KMS_KEY_ARN to that ARN, and set AWS_REGION.
- Grant the container's workload IAM role only kms:GetPublicKey and kms:Sign
  on that key ARN. Do not add AWS access keys to the Compose environment.

For the effect service, set GHOSTCAP_EFFECT_KEY_ID and
GHOSTCAP_EFFECT_KMS_KEY_ARN to the same immutable ARN, remove
effect_private_key from the sqlite-effect-service secrets list and remove
its top-level secrets definition. Ensure the workload role can sign with
that key. If the witness and effect service use different KMS keys, grant each
service access only to its own signing key.

The reference Compose template defaults to PEM so that it can be exercised
without AWS. The KMS switch is intentionally explicit: simply setting a KMS
environment variable without removing the PEM argument and mount is rejected
by the witness CLI rather than silently leaving two key sources configured.
The Compose template does not provide an AWS role by itself. Only use KMS mode
on a runtime where the default credential chain resolves to a short-lived
workload identity (for example, a cloud task/pod/instance role).

For external business APIs, use ghostcap_v06/external_effects.py. Enqueue the
provider request through the active SQLiteEffectTransaction; that writes the
outbox row in the same commit as the local effect. A separately scheduled
ExternalEffectWorker then calls the configured provider adapter using
the stable outbox_id as the provider's idempotency key. Ambiguous outcomes are
reconciled by provider lookup; only a confirmed NOT_FOUND can be retried.
The repository includes a Razorpay normal-refund adapter, but no Razorpay
credentials and no live Test Mode or production API call have been used.
Other providers need their own independently tested adapters.


## Isolated Render webhook staging ingress

The root `render.yaml` defines a separate, webhook-only Render staging service for validating Razorpay's HTTPS delivery contract. It runs the `ghostcap_v06.razorpay_webhook_service` ASGI app, uses a generated independent webhook secret, and stores its inbox/outbox/order schema under a dedicated 1 GB persistent disk in `/var/data`. The Blueprint uses the Singapore region and the smallest paid always-on compute plan. Automatic deploys are disabled so new branch commits do not silently change the public webhook receiver.

This staging ingress deliberately has **no refund worker, no Razorpay API keys, no order-creation API, and no customer OIDC identity service**. It can verify raw-body signatures, acknowledge supported signed deliveries, persist event IDs, deduplicate retries, and quarantine refund events that cannot be matched to an authoritative order/outbox record. It is not yet the production GHOSTCAP effect service and cannot finalize a real order refund until it is connected to the separately provisioned authoritative order/outbox service.

After the Blueprint is applied:
1. Confirm the service is live and `/healthz` is healthy.
2. Copy the public `/webhooks/razorpay` URL into the Razorpay **Test Mode** webhook configuration.
3. Retrieve the generated `GHOSTCAP_RAZORPAY_WEBHOOK_SECRET` only through Render's Dashboard and use it for the Test Mode webhook setup; never commit it or paste it into chat.
4. Send signed Test Mode webhook events and inspect the durable inbox/quarantine records using the operator's controlled access.
5. Keep refund dispatch disabled. Do not subscribe this isolated ingress to live-mode events.

The estimated recurring baseline is the current smallest paid compute plan plus 1 GB persistent storage; Render bills compute and disk separately. This staging service is not a substitute for backups, a multi-instance database, or production failover.
