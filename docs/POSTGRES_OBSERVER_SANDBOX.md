# PostgreSQL observer sandbox — GHOSTCAP v0.6

**Status:** bounded integration adapter and CI sandbox, not a production deployment or security certification.

## What is demonstrated

The repository CI job starts a real PostgreSQL 16 service container and launches `ghostcap_v06.postgres_observer` as a separate OS process. It exercises synthetic order lookup/refund operations against PostgreSQL tables and trigger-maintained audit rows.

Three principals are deliberately separated:

| Principal | Database access | Signing material |
|---|---|---|
| Test / application orchestrator | Uses the limited app role for tool operations; uses the capture-ledger key to seal the trace | Capture key only |
| Agent-side app role | SELECT on `public.orders`; UPDATE only on `status`, `refund_status`, and `refund_amount_cents`; no access to the audit table | None |
| Observer service role | SELECT only on `public.orders` and `public.ghostcap_effect_audit` | Observer Ed25519 private key |

The observer does not accept an effects array from the application. Its run lifecycle is:

1. `POST /v1/runs/begin` takes a repeatable-read, read-only snapshot and records the initial audit watermark before any tool side effects.
2. `POST /v1/calls/begin` checks that the global audit watermark still matches the previous completed checkpoint. The observer rejects concurrent calls within one run.
3. The tool executes its bounded operation. Any UPDATE to `public.orders` runs a SECURITY DEFINER trigger. The transaction must set transaction-local `ghostcap.run_id` and `ghostcap.call_id`; otherwise the trigger aborts the write.
4. `POST /v1/calls/complete` independently reads the after-state and audit rows since the checkpoint. It rejects unrelated writes, reconciles audit-derived changes with actual before/after state, validates supported tool results, signs a per-call receipt, and advances the durable run watermark.
5. After all tool calls finish, the capture ledger seals the trace. Its immutable `trace_sha256` is provided to `POST /v1/runs/finalize`.
6. Finalization rejects pending calls or unobserved writes since the previous completed call. It then reads a fresh authoritative snapshot and signs a separate run-finalization receipt bound to the run ID, sealed trace hash, state digest, and declared coverage.
7. The verifier consumes the trace and requires both the per-call receipts and the run-finalization receipt before strict effect PASS.

See [Run-finalization protocol](RUN_FINALIZATION_PROTOCOL.md) for the complete sequence and signed fields.

## Install and run the observer

Install the optional extra:

```bash
python -m pip install ".[postgres-observer]"
```

Prepare the bounded PostgreSQL schema, trigger, and roles using the reviewed migration in the integration test: [`tests/test_ghostcap_postgres_observer.py`](../tests/test_ghostcap_postgres_observer.py).

The observer database URL must authenticate as a dedicated SELECT-only role. The service refuses to start if that role has write privileges on the observed tables. Keep the private key in a secret manager or a file readable only by the observer service account.

Example local process configuration:

```bash
umask 077
export GHOSTCAP_OBSERVER_DATABASE_URL='postgresql://ghostcap_observer:...@db.internal/appdb'
export GHOSTCAP_OBSERVER_PRIVATE_KEY_FILE='/run/secrets/ghostcap-observer-ed25519.pem'
export GHOSTCAP_OBSERVER_KEY_ID='orders-observer-prod-v1'
export GHOSTCAP_OBSERVER_ID='orders-db-observer'
export GHOSTCAP_OBSERVER_BEARER_TOKEN='[random 32+ character token]'
export GHOSTCAP_OBSERVER_STATE_DB='/var/lib/ghostcap/observer-state.sqlite3'
python -m ghostcap_v06.postgres_observer --host 127.0.0.1 --port 8770
```

The observer state database stores active/finalized run lifecycle, final receipts, and final snapshots. It must be on durable protected storage with restricted filesystem permissions. Do not discard, roll back, or clone it as an empty database while retaining the same observer key and claiming continuity. The current adapter also keeps in-flight checkpoint tokens in process memory; run one observer process for this adapter.

The service binds to loopback by default. For remote deployment, put it behind authenticated TLS/mTLS ingress and pass `--allow-remote-bind` only after the network boundary is configured. The bearer token is additional endpoint authentication, not a substitute for TLS.

## Agent integration sequence

Open the observer run before any tool side effects:

```python
observer.begin_run(run_id=run_id)
```

For each call:

```python
checkpoint = observer.begin_call(
    run_id=run_id,
    call_id=call_id,
    tool="issue_refund",
    arguments={
        "order_id": order_id,
        "customer_id": customer_id,
        "amount_cents": amount_cents,
        "reason": reason,
    },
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

After all captured calls/results have been appended:

```python
sealed = capture_ledger.seal_run(run_id)
finalization = observer.finalize_run(
    run_id=run_id,
    trace_sha256=sealed["trace_sha256"],
)
evidence = capture_ledger.consume_run(run_id)
report = score_consumed_evidence(
    evidence,
    initial_state,
    finalization["state_snapshot"],
    expected_run_id=run_id,
    trusted_capture_public_keys=capture_public_keys,
    trusted_observer_public_keys=observer_public_keys,
    run_finalization_receipt=finalization["receipt"],
)
```

Use `PostgresObserverClient` from `ghostcap_v06.postgres_observer` for the HTTP calls. The per-call receipt binds run/call/tool/argument/result digests, before/after state digests, and audit metadata. The run-finalization receipt binds the final snapshot digest to the same observer trust root and exact capture trace hash. It also records the observer's completed-call count; the scorer requires that count to equal the number of verified per-call receipts in the sealed trace.

## Final-state provenance and boundary

A per-call receipt is not a run-end receipt. The scorer requires a separate run-finalization receipt when the contract requires effect coverage. It verifies the receipt against an out-of-band observer public-key pin, the expected run ID, the sealed trace SHA-256, the observer ID/key ID used on per-call receipts, and the matching signed coverage fields. It then compares the caller-supplied `orders` subtree to the finalization receipt's signed state digest. Missing, invalid, stale, mismatched, or out-of-scope run-finalization evidence prevents strict PASS.

The trigger updates a singleton `public.ghostcap_audit_clock` row in the same transaction as each audit record. The row lock is held until commit, so concurrent writers serialize watermark allocation in commit order rather than relying on `BIGSERIAL` ID allocation order. The observer persists the clock watermark at run start and after each successfully completed call. Any in-scope audited write that occurs outside an observed call, including between the last call and finalization, prevents the next call or finalization from being accepted. A finalized run is idempotent for its exact trace hash; a different trace hash, a new call, or a second attempt to open the run is rejected.

The receipt defines a **point-in-time run boundary**. It does not freeze PostgreSQL or stop an independent database writer after finalization. The orchestrator must stop and await all in-scope writers before requesting finalization. The current read-only observer does not implement a database-wide write lock or prove that no transaction was already in flight at the snapshot boundary. This remains a race/concurrency assumption for independent review and production hardening.

The declared coverage remains only `public.orders.*`. It does not authenticate unrelated application state or claim complete coverage outside this schema.

## CI evidence

The `postgres-observer-integration` job in `.github/workflows/tests.yml` starts PostgreSQL 16 and runs:

- `tests/test_ghostcap_postgres_observer.py` — separate-process role checks, source-verified calls, receipt integrity, lifecycle, transaction-serialized audit-clock ordering, watermark, and replay tests;
- `tests/test_ghostcap_postgres_run_end_snapshot.py` — adversarial stale per-call snapshot challenge.

The tests cover a successful refund with both receipt layers, tampered caller final state, missing/tampered per-call receipts, a write after run start but before the first call, finalization idempotence and trace binding, late-call rejection, fabricated lookup results, over-refunds, read-only privileges, trigger attribution, and checkpoint replay. The stale-snapshot regression attempts a permitted app-role write after the last tool call but before finalization; the observer must refuse to finalize, and strict scoring must reject the earlier per-call snapshot.

The CI harness runs the app and observer as separate processes under the same GitHub-hosted runner account. It demonstrates process and database-role separation in a disposable sandbox, not isolation against compromised runner administration or host root.

## Exact limits and next production gate

This adapter observes only `public.orders.*`. It does not cover arbitrary tables, queues, external HTTP APIs, email, payment gateways, or other effects. The app role and trigger are intentionally restricted to a small set of columns. A real integration must define and enforce its own complete effect surface.

The observer's durable lifecycle record is local SQLite, and in-flight checkpoint state is process memory. Loss or rollback of the state database weakens the one-time lifecycle guarantee; service restart during a call loses the checkpoint and must lead to a non-pass/new run. The observer is a single-process reference adapter, not a horizontally scaled service.

Before a customer pilot:
- run the observer under a separate OS/service identity or isolated host, not merely another process under the same account;
- provision the observer key from a secret manager or HSM and pin its public key in verifier configuration;
- retain and protect the observer lifecycle database with durable backups/rollback detection;
- quiesce all in-scope writers before finalization or implement a cooperative writer gate/transaction boundary;
- use a customer-managed database role with only the minimum required SELECT privileges;
- make audit retention, immutability, event scope, concurrency, transaction correlation, and post-finalization semantics explicit;
- bind provider transaction/request IDs into provider-specific receipts; and
- have an independent reviewer verify the threat model, key custody, trigger coverage, race conditions, replay behavior, and failure handling.

This work provides a testable reference for one bounded PostgreSQL workflow. It does not establish general side-effect completeness or certify GHOSTCAP as safe.
