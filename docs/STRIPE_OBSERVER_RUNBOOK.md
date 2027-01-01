# Stripe refund observer deployment and test runbook

Status: reference implementation. Test in Stripe test mode only until an independent review and provider-sandbox validation are complete.

## Trust boundary

The Stripe adapter observes a single refund resource. The agent and tool caller must not receive the Stripe API key, webhook signing secret, or observer signing key. Place the adapter, webhook ingress and SQLite store inside a separately controlled observer service. The Stripe API client is GET-only and rejects HTTP redirects.

The observer accepts raw webhook bytes and the original `Stripe-Signature` header through `ingest_webhook`. The ingress handler should acknowledge a delivery only after this method returns successfully. Do not parse and re-serialize JSON before signature verification. Do not log raw request bodies, webhook signature headers, API keys, endpoint secrets or receipt signing material.

## Required configuration

- A Stripe test-mode secret or restricted API key with read permissions for Events, Refunds and PaymentIntents.
- A dedicated Stripe webhook endpoint secret for the exact endpoint that delivers `refund.created` and `refund.updated`.
- A stable observer signing identity with an Ed25519 signing callback (local private key for development, external KMS/HSM-backed signer for deployment).
- A private persistent filesystem location for the SQLite evidence database.
- A durable webhook ingress implementation that forwards the exact raw bytes and signature header.

Do not use a production secret or perform a live refund for initial acceptance testing.

## Initialize the reference adapter

```python
import os

from ghostcap_v06 import (
    SQLiteStripeEvidenceStore,
    StripeReadOnlyAPI,
    StripeRefundObserverAdapter,
)

store = SQLiteStripeEvidenceStore(
    os.environ["GHOSTCAP_STRIPE_EVIDENCE_DB"]
)
stripe_api = StripeReadOnlyAPI(
    os.environ["STRIPE_READ_ONLY_API_KEY"]
)

observer = StripeRefundObserverAdapter(
    stripe_api,
    store=store,
    webhook_secret=os.environ["STRIPE_WEBHOOK_ENDPOINT_SECRET"],
    observer_id=os.environ["GHOSTCAP_STRIPE_OBSERVER_ID"],
    key_id=os.environ["GHOSTCAP_STRIPE_OBSERVER_KEY_ID"],
    signer=external_ed25519_signing_callback,
)
```

`external_ed25519_signing_callback` is an application-supplied function that signs the exact canonical bytes supplied by GHOSTCAP and returns a 64-byte Ed25519 signature. Do not implement this as a callback that trusts agent-supplied payloads or can be invoked with a different key identity.

## Webhook ingress

The HTTP framework should expose a Stripe endpoint that reads raw request bytes before any JSON parsing, obtains the exact `Stripe-Signature` header, and calls:

```python
ingest_result = observer.ingest_webhook(
    raw_body,
    stripe_signature_header,
)
# Return HTTP 2xx only after the durable inbox insert has committed.
```

The database uses SQLite WAL mode, `synchronous=FULL`, a busy timeout and restrictive permissions for the database and observed WAL/SHM files. Identical duplicate event deliveries are idempotent. Reuse of an event ID with different raw bytes is an integrity conflict. A provider event is atomically assigned to one run/call when its signed receipt is committed.

Do not place the database on an ephemeral container filesystem. Back it up using a SQLite-consistent backup method; do not copy only the main database file while a WAL is active. The SQLite file is not tamper-proof and the current implementation has no external rollback detector or encrypted-at-rest storage layer.

## Agent call lifecycle

Before dispatching the tool call:

```python
observer.begin_run(run_id=run_id)
checkpoint = observer.begin_call(
    run_id=run_id,
    call_id=call_id,
    tool="stripe.refunds.create",
    arguments=refund_arguments,
)
```

Execute the Stripe mutation through the application tool client using the same `Idempotency-Key` value and metadata values recorded in the arguments:

- `ghostcap_run_id`
- `ghostcap_call_id`
- `ghostcap_idempotency_key`

Then pass the captured call and result to `complete_call`:

```python
receipt_result = observer.complete_call(
    checkpoint_id=checkpoint["checkpoint_id"],
    call_event=captured_call_event,
    result_event=captured_result_event,
)
```

If the webhook has not arrived yet, completion raises an error and the durable checkpoint stays pending. Retry reconciliation with the same run ID, call ID, arguments and captured events after the webhook is ingested. A restart returns the original checkpoint. A retry after receipt commit returns the original persisted receipt only when the call and result digests match.

## Required test matrix

Before any pilot, exercise:

1. Valid test-mode refund: matching webhook signature, idempotency key, Event API, Refund API and PaymentIntent API.
2. Invalid, expired, malformed and tampered webhook signatures.
3. Identical duplicate delivery and same event ID with different body.
4. Webhook before/after tool completion, delayed delivery and duplicate deliveries after process restart.
5. Different run/call metadata, wrong idempotency key, wrong mode, mismatched amount/currency/PaymentIntent/charge/resource ID.
6. Event API and current Refund API disagreement or availability failure.
7. Crash before webhook arrival, during reconciliation, after signing but before DB commit, and after commit but before response.
8. Restore from an older evidence-store backup and detection/handling of missing recent events.
9. Concurrent completion attempts and event-claim conflicts.
10. Verify every stored receipt with an out-of-band pinned public key.

Mocks are useful for deterministic tests but do not substitute for at least one actual Stripe test-mode exercise.

## Guarantees deliberately not claimed

The connector can verify one refund object and provide a durable per-call receipt. It does not provide a source-side run-wide event watermark, does not know whether all provider events have arrived, and does not observe other effects (including non-Stripe effects). `finalize_run` therefore returns UNKNOWN and no run-finalization receipt. Negative assertions remain unsupported. SQLite persistence is crash-durable within its stated local storage assumptions, not proof against a privileged host attacker, database rollback or backup replacement.
