# GHOSTCAP run-finalization protocol

**Status:** Implemented and maintainer-tested on draft PR #137. The run-end challenge passed 15 PostgreSQL tests; the standard workflow passed Python 3.10/3.11/3.12 and the 14-test PostgreSQL observer integration suite on code-bearing commit `b67f9c5489309bbff185643cee0fe3ff0e82c16b`. Follow-up commits are limited to a clarifying test comment and documentation updates; production code has not changed since that tested code-bearing commit. The dependency audit remains failed on Pillow 13.0.0 / CVE-2026-137940. This is a bounded reference protocol, not a production certification.

## Why a second observer receipt is necessary

A per-call observer receipt says what the observer saw at the end of one tool call. It does not establish the state at the end of the whole captured run. Comparing caller-supplied state only with the last per-call receipt leaves a gap: a later unobserved write can change the authoritative database while an older per-call snapshot still matches the scorer input.

The run-finalization protocol makes the final snapshot a separate signed object. It is bound to the immutable capture trace hash, the expected run ID, the observer key, and the observer-declared state coverage. Strict effect PASS requires this receipt; per-call receipts remain necessary for evidence about each supported tool call.

## Protocol sequence

1. **Open the observer run before any tool side effects.** Call `PostgresObserverClient.begin_run(run_id=...)`. The observer takes a repeatable-read, read-only snapshot, records the initial audit watermark, and persists an active run record in its local state database.
2. **Observe calls serially.** Each call must use `begin_call` then `complete_call`. The observer checks the audit watermark has not changed since the previous completed call, reconciles audit rows to the authoritative before/after state, and advances the durable watermark only after successful verification. Concurrent calls within one run are rejected.
3. **Seal the capture trace.** After the agent/tool execution has ended and all captured events have been appended, call `CaptureLedger.seal_run(run_id)`. This freezes and signs the trace; retain the returned `trace_sha256`.
4. **Finalize with the observer.** Call `PostgresObserverClient.finalize_run(run_id=..., trace_sha256=...)`. Finalization is rejected if a checkpoint is still pending, if there was an in-scope audit write since the last completed call, or if the run is not active. On success the observer reads a fresh authoritative snapshot and signs a run-finalization receipt bound to that exact trace hash.
5. **Consume and score once.** Consume the sealed trace, then call `score_consumed_evidence(..., run_finalization_receipt=finalization["receipt"])`. Strict effect PASS requires both valid per-call receipts and a valid run-finalization receipt whose signed coverage and state digest match the supplied final-state subtree.

Example orchestration:

```python
run_id = capture_ledger.create_run(contract)["run_id"]
observer.begin_run(run_id=run_id)

# For each supported tool call:
checkpoint = observer.begin_call(
    run_id=run_id,
    call_id=call_id,
    tool=tool_name,
    arguments=arguments,
)
# Append the call, execute the bounded operation, then:
observed = observer.complete_call(
    checkpoint_id=checkpoint["checkpoint_id"],
    call_event=call_event,
    result_event=result_event,
)
# Append tool_result with observed["receipt"] to the capture ledger.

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

## Signed fields and replay constraints

The finalization payload is signed with the observer's Ed25519 key and includes:
- protocol scheme, observer ID, key ID, run ID, and exact capture `trace_sha256`;
- canonical digest of the scoped final snapshot;
- signed coverage metadata identifying source, scope, state path, database, observer role, and audit watermark;
- explicit finalization boundary metadata, completed observer-call count, and a timestamp.

The observer stores the final receipt and snapshot in a local SQLite state database. Repeating finalization for the same run and trace returns the same receipt. Attempting to finalize the run against another trace, open a new call after finalization, or reopen the same run ID is rejected. The state database must be on durable protected storage and retained with the observer's trust configuration; losing or rolling it back weakens the one-time lifecycle guarantee and must be treated as a trust-boundary incident.

## What is guaranteed—and what is not

For this adapter, the declared surface is only `public.orders.*`, backed by the trigger-maintained `public.ghostcap_effect_audit`. The trigger increments a singleton `public.ghostcap_audit_clock` row in the same transaction as each audit insert. That row lock is held until commit, serializing watermark allocation in commit order so a later-committing transaction cannot reveal an audit entry behind a previously observed `BIGSERIAL` maximum. The observer persists the clock watermark at run start and after each verified call. A change outside a verified call makes the next call or finalization fail closed. The observer does not infer missing writes as harmless.

The finalization receipt defines a **point-in-time run boundary**. It does not freeze PostgreSQL, prevent an independent database writer from changing data after that boundary, or prove that no transaction was already in flight when the snapshot was taken. The orchestrator must stop and await all in-scope writers before requesting finalization. This reference adapter does not implement a database-wide write lock or a cooperative writer gate, so concurrent/in-flight commit behavior remains an explicit deployment assumption and an independent-review question.

The durable SQLite lifecycle record prevents accidental reuse across ordinary observer restarts, but it is not tamper-proof against an attacker who can alter the observer host or its state volume. The in-flight checkpoint map remains process memory, so run the observer as one service process for this adapter; a restart during a call causes that checkpoint to be lost and the run must not be treated as successfully finalized.

The app and observer run as separate processes in CI but under the same GitHub-hosted runner account. This is not isolation against host/root compromise. No payment provider, customer system, production database, or live refund is involved.

## Required tests

The PostgreSQL 16 integration suite covers:
- normal refund with signed per-call and run-finalization receipts;
- caller final-state tampering;
- invalid or missing per-call receipts;
- stale per-call snapshot after an unobserved pre-finalization write (finalization must fail and strict PASS must be false);
- idempotent finalization, trace mismatch, and calls after finalization;
- a write after run start but before the first call;
- fabricated lookup result, over-refund, role privileges, trigger attribution, and checkpoint replay;
- the SQLite capture-service test fixture creating a trace-bound test run-final receipt and rejecting missing or tampered per-call receipts.

A green test run is maintainer-run evidence for this bounded fixture. It is not an independent security review.
