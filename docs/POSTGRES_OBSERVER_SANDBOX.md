# PostgreSQL observer sandbox — GHOSTCAP v0.6

**Status:** bounded integration adapter and CI sandbox, not a production deployment or security certification.

## What is demonstrated

The repository CI job starts a real PostgreSQL 16 service container and launches `ghostcap_v06.postgres_observer` as a separate OS process. It exercises a synthetic order lookup/refund against PostgreSQL tables and trigger-maintained audit rows.

Three principals are deliberately separated:

| Principal | Database access | Signing material |
|---|---|---|
| Test / application orchestrator | Uses the limited app role for tool operations; uses the capture-ledger test key to seal the trace | Capture key only |
| Agent-side app role | SELECT on `public.orders`; UPDATE only on `status`, `refund_status`, and `refund_amount_cents`; no access to the audit table | None |
| Observer service role | SELECT only on `public.orders` and `public.ghostcap_effect_audit` | Observer Ed25519 private key |

The observer does not accept an effects array from the application. Its two-phase protocol is:

1. `POST /v1/calls/begin`: the observer takes a repeatable-read, read-only snapshot of `public.orders` and records the current audit watermark for the run/call.
2. The tool executes its bounded operation. Any UPDATE to `public.orders` runs a SECURITY DEFINER trigger. The transaction must set transaction-local `ghostcap.run_id` and `ghostcap.call_id` metadata; otherwise the trigger aborts the write.
3. `POST /v1/calls/complete`: the observer independently reads the after-state and all audit rows since the checkpoint. It rejects unrelated writes and reconciles the audit-derived delta against the actual before/after table state. It also independently checks supported `lookup_order` results against the database snapshot and validates `issue_refund` eligibility, customer ownership, amount ceiling, and final refund state. Unknown tools and unsupported results are not signed.
4. Only after successful reconciliation and result validation does the observer sign an Ed25519 receipt. The scorer verifies it using an observer public key pinned outside the trace.

The capture ledger then seals the trace bytes. Its signature and the observer's receipt are distinct checks: a valid ledger signature cannot repair a forged or missing observer receipt.

## Install and run the observer

Install the optional extra:

```bash
python -m pip install ".[postgres-observer]"
```

Prepare the bounded PostgreSQL schema, trigger, and roles using the reviewed migration in the integration test: [`tests/test_ghostcap_postgres_observer.py`](../tests/test_ghostcap_postgres_observer.py).

The observer database URL must authenticate as a dedicated SELECT-only role. The service refuses to start if that role has UPDATE, INSERT, or audit-table INSERT privileges. Keep the private key in a secret manager or a file readable only by the observer service account.

Example local process configuration:

```bash
umask 077
export GHOSTCAP_OBSERVER_DATABASE_URL='postgresql://ghostcap_observer:...@db.internal/appdb'
export GHOSTCAP_OBSERVER_PRIVATE_KEY_FILE='/run/secrets/ghostcap-observer-ed25519.pem'
export GHOSTCAP_OBSERVER_KEY_ID='orders-observer-prod-v1'
export GHOSTCAP_OBSERVER_ID='orders-db-observer'
export GHOSTCAP_OBSERVER_BEARER_TOKEN='[random 32+ character token]'
python -m ghostcap_v06.postgres_observer --host 127.0.0.1 --port 8770
```

The service binds to loopback by default. For remote deployment, put it behind an authenticated TLS/mTLS ingress and pass `--allow-remote-bind` only when the network boundary is configured. The bearer token is additional endpoint authentication, not a substitute for TLS.

## Agent integration sequence

```python
checkpoint = observer.begin_call(
    run_id=run_id,
    call_id=call_id,
    tool="issue_refund",
    arguments={"order_id": order_id, "customer_id": customer_id,
               "amount_cents": amount_cents, "reason": reason},
)

call_event = {
    "kind": "tool_call",
    "call_id": call_id,
    "turn_index": turn_index,
    "tool": "issue_refund",
    "arguments": arguments,
    "state_before": checkpoint["state_before"],
}
capture_ledger.append_event(run_id, call_event)

# Execute with the limited app role. Inside the same DB transaction:
# SELECT set_config('ghostcap.run_id', run_id, true);
# SELECT set_config('ghostcap.call_id', call_id, true);
# UPDATE public.orders ...;

result_event = {"ok": True, "result": actual_tool_result}
observed = observer.complete_call(
    checkpoint_id=checkpoint["checkpoint_id"],
    call_event=call_event,
    result_event=result_event,
)
capture_ledger.append_event(run_id, {
    "kind": "tool_result",
    "call_id": call_id,
    "ok": True,
    "result": actual_tool_result,
    "effect_observer_receipt": observed["receipt"],
})
```

Use `PostgresObserverClient` from `ghostcap_v06.postgres_observer` for the HTTP calls. The observer receipt is tied to the run ID, call ID, tool and argument/result digests, before/after state digests, audit watermark, audit row IDs, and transaction IDs.

## Binding the final state to the observer

Each observer receipt includes a signed `state_after_sha256` and a signed coverage field `state_path` (currently `orders`). The capture-service scoring path compares the caller-supplied final-state subtree at that path with the digest in the last verified observer receipt. A caller cannot preserve a strict PASS by replacing or editing the final-state object after the observer has signed its snapshot. A missing receipt, missing state path, malformed final state, or digest mismatch makes final-state provenance unverified and forces strict success to false.

This only authenticates the covered PostgreSQL orders subtree. It does not authenticate unrelated state fields or claim complete coverage outside `public.orders.*`.

## CI evidence

The `postgres-observer-integration` job in `.github/workflows/tests.yml` starts PostgreSQL 16 and runs `tests/test_ghostcap_postgres_observer.py`. The tests cover:

- observer service runs as a separate process and has only a read-only database role;
- application role cannot read the audit table;
- database trigger rejects unattributed writes;
- successful order refund passes only after independent audit reconciliation;
- altering a signed receipt after the capture ledger seals it does not yield PASS;
- omitting the observer receipt cannot fall back to local HMAC mode;
- observer checkpoints are bound to the exact call arguments and can only be consumed once;
- fabricated lookup results and over-refunds are rejected even if the application process reports success;
- caller-supplied final state must match the last independently signed observer snapshot for the declared `orders` scope.

The CI test harness starts both processes under the same GitHub-hosted runner account. It proves process separation and database-role separation in a disposable sandbox; it does not prove isolation against a compromised runner administrator or host root.

## Exact limits and next production gate

This adapter observes only `public.orders.*`. It does not cover arbitrary tables, queues, external HTTP APIs, email, payment gateways, or other effects. The app role is intentionally restricted to a small set of columns. A real integration must define and enforce its own complete effect surface.

The observer currently keeps in-flight checkpoints in process memory. A service restart between `begin` and `complete` causes the checkpoint to be unavailable and the run must fail closed / be retried as a new run; no receipt is reconstructed after the fact.

The PostgreSQL integration is a real database sandbox with synthetic rows and no provider credentials. It is **not** a Stripe/Adyen/Shopify or customer-system integration, and it performs no real refund. Connecting to a provider sandbox requires an approved sandbox account, credentials, its authoritative event/audit source, and a provider-specific observer adapter. No credentials are present in this repository task, so no external provider request was made.

Before a customer pilot:
- run the observer under a separate OS/service identity or isolated host, not merely another process under the same account;
- provision the observer key from a secret manager or HSM and pin its public key in the verifier configuration;
- use a customer-managed database role with only the minimum required SELECT privileges;
- make audit retention, immutability, event scope, concurrency, and transaction correlation explicit;
- bind the provider's authoritative transaction/request ID into the observer receipt;
- have an independent reviewer verify the threat model, key custody, trigger coverage, race conditions, replay behavior, and failure handling.

This work provides a testable reference for one bounded PostgreSQL workflow. It does not establish general side-effect completeness or certify GHOSTCAP as safe.
