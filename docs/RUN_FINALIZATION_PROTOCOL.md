# GHOSTCAP run-finalization protocol

**Status:** Draft PR #137 includes the PostgreSQL run-finalization fence, direct-only observer-role preflight, and a durable global incomplete-checkpoint capacity limit. On PR head `52c00215a8ae18e0786d7f04acff3b2bbe56a078`, the dedicated PostgreSQL adversarial workflow [#52793687088](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52793687088) passed both PostgreSQL suites (19 observer tests and 20 run-end tests). Standard Tests [#52793687182](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52793687182) passed Python 3.10/3.11/3.12 and PostgreSQL observer integration. CodeQL [#52793687175](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52793687175), secret scan [#52793687165](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52793687165), and SBOM [#52793687586](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52793687586) passed. Dependency audit failed on one unresolved `pillow 13.0.0 / CVE-2026-137940` finding; the Codex OSS reality-gap job was skipped. These are maintainer-run tests in a bounded PostgreSQL 16/SQLite reference setup, not an independent audit or production certification.

## Why a second observer receipt is necessary

A per-call observer receipt says what the observer saw at the end of one tool call. It does not establish the state at the end of the whole captured run. Comparing caller-supplied state only with the last per-call receipt leaves a gap: a later unobserved write can change the authoritative database while an older per-call snapshot still matches the scorer input.

The run-finalization protocol makes the final snapshot a separate signed object. It is bound to the immutable capture trace hash, the expected run ID, the observer key, and the observer-declared state coverage. Strict effect PASS requires this receipt; per-call receipts remain necessary for evidence about each supported tool call.

## Protocol sequence

1. **Open the observer run before any tool side effects.** Call `PostgresObserverClient.begin_run(run_id=...)`. The observer takes a repeatable-read, read-only snapshot, records the initial audit watermark, and persists an active run record in its local state database.
2. **Observe calls serially.** Each call must use `begin_call` then `complete_call`. The observer checks the audit watermark has not changed since the previous completed call, reconciles audit rows to the authoritative before/after state, and advances the durable watermark only after successful verification. Concurrent calls within one run are rejected.
3. **Seal the capture trace.** After the agent/tool execution has ended and all captured events have been appended, call `CaptureLedger.seal_run(run_id)`. This freezes and signs the trace; retain the returned `trace_sha256`.
4. **Finalize with the observer.** Call `PostgresObserverClient.finalize_run(run_id=..., trace_sha256=...)`. Finalization is rejected if a checkpoint is pending or the audit watermark changed. The observer holds its SQLite lifecycle write reservation while invoking a narrowly scoped `SECURITY DEFINER` PostgreSQL function. That function locks the same audit-clock row used by the write trigger, verifies the expected watermark, stores the immutable run ID / trace hash / final snapshot / call count marker, and returns the snapshot. The observer then signs the run-finalization receipt. The trigger checks the marker after acquiring the clock row, so a delayed write tagged with that run ID is rejected.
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

The observer stores the final receipt and snapshot in a local SQLite state database. Repeating finalization for the same run and trace returns the same receipt. Attempting to finalize the run against another trace, open a new call after finalization, or reopen the same run ID is rejected. Concurrent finalization requests from independent observer instances using separate local lifecycle databases are serialized by the PostgreSQL audit-clock row: identical trace hashes converge on one immutable database marker and the same receipt, while competing trace hashes have exactly one winner and the other request is rejected. This is covered by explicit two-observer concurrency regressions. The state database must be on durable protected storage and retained with the observer's trust configuration; losing or rolling it back weakens the one-time lifecycle guarantee and must be treated as a trust-boundary incident.

## Observer login-role requirements

The observer must connect directly as its dedicated login role (`session_user = current_user`). That login must have no membership in any other PostgreSQL role, including non-inheriting memberships with `SET TRUE` or memberships with `ADMIN OPTION`. It must not be superuser, have CREATEROLE/CREATEDB/REPLICATION/BYPASSRLS attributes, own the observer's security-definer routines or schema, or hold direct mutation/trigger privileges on the monitored and evidence tables. Grant only the explicit SELECT permissions and the narrowly scoped finalization-function EXECUTE permission.

The preflight deliberately rejects all role memberships rather than attempting to infer whether a membership is harmless today. This prevents a pre-existing role-switch path from being used by the observer identity at startup and keeps its initial authority auditable. It is not continuous role-change monitoring: a superuser or administrator can still alter memberships or grants later, and those privileged changes remain outside this observer's self-protection. The PostgreSQL integration regression creates a `NOINHERIT, SET TRUE` membership, demonstrates that `SET ROLE` exposes UPDATE, and requires observer startup to reject that identity.

## Bounded incomplete-checkpoint capacity

The observer also applies a durable global admission limit to unfinished calls. `max_pending_checkpoints` defaults to 64 and accepts values from 1 through 4096. The service reads it from `GHOSTCAP_OBSERVER_MAX_PENDING_CHECKPOINTS` or `--max-pending-checkpoints`. The selected value is pinned in the shared SQLite `observer_settings` table; observer instances cannot silently disagree while sharing the same lifecycle database.

Inside `BEGIN IMMEDIATE`, `begin_call` sums `pending_count` across active runs before reserving another slot. Because SQLite serializes writers, observer instances sharing that database cannot exceed the configured cap by independently admitting calls. The durable slot is reserved before the PostgreSQL snapshot is read or caller arguments are copied, so a capacity-rejected call does not perform those operations or retain another in-memory checkpoint payload. A full capacity returns a conflict.

There is no automatic checkpoint expiry. After a crash, an unfinished durable slot remains occupied and finalization fails closed. This is intentional: the tool action may already have happened, and automatically clearing the slot could hide an unresolved side effect. Recovery requires operator reconciliation of the authoritative source-system state and corresponding audit records; do not delete or rewrite pending rows ad hoc. This cap bounds outstanding checkpoint state but does not, by itself, provide HTTP rate limiting, general denial-of-service protection, or rollback resistance for the SQLite file.

## SQLite lifecycle rollback detection

The lifecycle database is still a local SQLite file, but the observer now maintains a separate monotonic run-progress anchor in PostgreSQL for each `observer_id` and `state_instance_id`. The anchor is advanced through narrowly scoped `SECURITY DEFINER` functions; the observer login receives SELECT and EXECUTE only, never direct table writes.

The anchor records run start identity and watermark, the last accepted audit watermark, completed-call count, the pending call ID, and finalization status/trace hash. The observer compares its complete local run set with the anchor set at startup, and checks the corresponding anchor before accepting or completing a call and before finalization. A SQLite restore that removes a run, rewinds a completed call, changes the pending call, changes the run identity, or rolls back finalization is rejected. A crash after PostgreSQL commits finalization but before the local SQLite cache is updated is recoverable only by retrying finalization with the exact same trace hash; the PostgreSQL marker remains authoritative.

### Rollout and recovery

Apply [`sql/ghostcap-observer-run-anchors.sql`](../sql/ghostcap-observer-run-anchors.sql) as the database owner after the existing orders, audit-clock, effect-audit, and run-finalization tables exist and before starting the new observer version. The migration replaces the old four-argument finalizer with the six-argument anchor-aware routine and creates an owner-managed `public.ghostcap_observer_instances` registry. The observer role receives SELECT on the registry and anchor table plus EXECUTE on the four scoped routines, but no direct mutation privileges.

**Register each approved observer/state-instance pair as the database owner before starting it.** For the default identity, calculate the value from the absolute SQLite path:

```sh
python -c "import hashlib,pathlib; print(hashlib.sha256(str(pathlib.Path('var/ghostcap-observer-state.sqlite3').resolve()).encode()).hexdigest())"
```

Then insert that value and the configured observer ID into the registry:

```sql
INSERT INTO public.ghostcap_observer_instances
    (observer_id, state_instance_id, database_name, database_role)
VALUES
    ('<observer-id>', '<calculated-or-explicit-stable-id>',
     current_database(), 'ghostcap_observer');
```

The observer login cannot register new identities, enable them, or modify the registry. Multiple local state instances may be approved under one observer ID when intentionally needed, but each must be registered by the database owner. Changing `GHOSTCAP_OBSERVER_STATE_INSTANCE_ID` to an unregistered value now fails at startup and is also rejected by the PostgreSQL lifecycle routines.

The new code intentionally does **not** auto-enrol old SQLite lifecycle rows into PostgreSQL: doing so would trust the very local state being protected. For an existing deployment, reconcile every active/incomplete run against the source database and capture ledger, retain required finalized evidence, then provision a fresh trusted SQLite lifecycle database and register its identity before starting the new observer. Do not delete PostgreSQL anchors or finalization markers to get the service to start.

The default `state_instance_id` is SHA-256 of the absolute SQLite path. Keep it stable across restarts and restores. When relocating a valid state file, reuse its already approved stable ID through `GHOSTCAP_OBSERVER_STATE_INSTANCE_ID`; the local history must travel with it. A different ID is a new trust identity and requires explicit database-owner registration. Registration must never be treated as a way to recover stale or missing state.

This detects rollback only against the same retained PostgreSQL database and the same observer/state-instance identity. It does not make SQLite tamper-proof, protect against a PostgreSQL superuser/administrator or host compromise, preserve in-flight Python checkpoint tokens, or help if both the SQLite file and its PostgreSQL anchors are rolled back/deleted together. The SQL owner and trigger/schema integrity remain trust assumptions. A mismatch requires operator reconciliation; never clear the pending call or rewrite anchors by hand.

## Revocation and controlled state-identity rotation

### Revoking an observer identity

The database owner can disable an approved pair without deleting its history:

```sql
UPDATE public.ghostcap_observer_instances
   SET enabled = FALSE
 WHERE observer_id = '<observer-id>'
   AND state_instance_id = '<state-instance-id>';
```

A disabled identity is rejected at observer startup and by each of the four PostgreSQL lifecycle routines (open run, reserve call, complete call, and finalize run). Those routines share-lock the approved registry row while executing. An owner update to `enabled` therefore waits for a lifecycle SQL operation that already acquired approval, and later operations see the disabled state.

**Revocation is terminal, not a reversible pause.** The migration records an immutable `revoked_at` timestamp when an owner disables an identity. A database trigger and consistency constraint reject re-enabling that row or clearing its revocation marker. Registry identity fields (observer ID, state-instance ID, database, role, and registration time) are immutable, and registry rows cannot be deleted or truncated; these rules prevent moving or deleting a revoked key to make the same identity reusable. Existing rows that were already disabled when this migration is applied are conservatively backfilled as revoked. Register a new `state_instance_id` for a replacement identity; use the planned rotation procedure below when preserving history is required.

**Migration recovery:** the lifecycle-anchor migration runs in one PostgreSQL transaction. If any statement fails, PostgreSQL rolls back the column addition, legacy-row backfill, trigger/constraint installation, and routine changes together. Resolve the underlying DDL dependency or schema error, then rerun the complete migration; do not manually preserve only part of its DDL. Reapplying a completed migration is intended to be idempotent and must retain existing run anchors, finalization receipts, and revocation timestamps.

**Revocation is not an emergency stop for a tool action already in flight.** It does not undo an application-side write, cancel a Python checkpoint token, or reconcile the SQLite and PostgreSQL lifecycle stores. Stop new tool admission and quiesce the observer before disabling the row. Do not revoke while a call is pending: the observer's local SQLite progress and PostgreSQL anchor are advanced in separate transactions, so a mid-call revocation can leave the run requiring operator reconciliation.

### Rotating a state-instance identity

A state-instance rotation preserves history; it is **not** a fresh registration with an empty SQLite file. It changes the key used for the existing PostgreSQL lifecycle anchors while retaining the corresponding SQLite run database.

Use this only as a planned maintenance operation:

1. Stop all observer processes using the old identity, stop new tool admission, and wait for all in-flight observer/database transactions to finish. Keep the source SQLite file and its WAL state protected.
2. Take a consistent SQLite backup with SQLite's backup API after the observer is stopped. Check that every active row has `pending_count = 0` and `pending_call_id IS NULL`. Do not rotate if a call is pending or its outcome is uncertain.
3. As the database owner, run the following transaction. Replace the three placeholders with exact values. It takes exclusive table locks so lifecycle routines cannot race the anchor move; verifies that the old identity is enabled, the new identity is unused, and no PostgreSQL checkpoint is pending; creates the new approval; moves every old anchor (active and finalized); and disables the old approval. The existing `ghostcap_run_finalizations` rows are retained unchanged.

```sql
BEGIN;

LOCK TABLE public.ghostcap_observer_instances IN ACCESS EXCLUSIVE MODE;
LOCK TABLE public.ghostcap_observer_run_anchors IN ACCESS EXCLUSIVE MODE;

DO $rotation$
DECLARE
    source public.ghostcap_observer_instances%ROWTYPE;
    old_id TEXT := '<old-state-instance-id>';
    new_id TEXT := '<new-state-instance-id>';
    observer TEXT := '<observer-id>';
BEGIN
    IF new_id = '' OR old_id = new_id THEN
        RAISE EXCEPTION 'new observer state-instance ID is invalid';
    END IF;

    SELECT * INTO source
      FROM public.ghostcap_observer_instances
     WHERE observer_id = observer AND state_instance_id = old_id
     FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'source observer identity is missing';
    END IF;
    IF source.enabled IS DISTINCT FROM TRUE THEN
        RAISE EXCEPTION 'source observer identity is disabled';
    END IF;
    IF EXISTS (
        SELECT 1 FROM public.ghostcap_observer_instances
         WHERE observer_id = observer AND state_instance_id = new_id
    ) THEN
        RAISE EXCEPTION 'target observer identity is already registered';
    END IF;
    IF EXISTS (
        SELECT 1 FROM public.ghostcap_observer_run_anchors
         WHERE observer_id = observer AND state_instance_id = old_id
           AND pending_call_id IS NOT NULL
    ) THEN
        RAISE EXCEPTION 'source identity has an incomplete PostgreSQL checkpoint';
    END IF;
    IF EXISTS (
        SELECT 1 FROM public.ghostcap_observer_run_anchors
         WHERE observer_id = observer AND state_instance_id = new_id
    ) THEN
        RAISE EXCEPTION 'target identity already has lifecycle anchors';
    END IF;

    INSERT INTO public.ghostcap_observer_instances
        (observer_id, state_instance_id, database_name, database_role, enabled)
    VALUES (observer, new_id, source.database_name, source.database_role, TRUE);

    UPDATE public.ghostcap_observer_run_anchors
       SET state_instance_id = new_id
     WHERE observer_id = observer AND state_instance_id = old_id;

    UPDATE public.ghostcap_observer_instances
       SET enabled = FALSE
     WHERE observer_id = observer AND state_instance_id = old_id;
END
$rotation$;

COMMIT;
```

4. Deploy the exact SQLite backup with the new `GHOSTCAP_OBSERVER_STATE_INSTANCE_ID`. Start one observer only after the transaction commits. Startup must reconcile the copied local run set with the moved PostgreSQL anchors. Keep the old SQLite backup and the disabled registry row for rollback investigation; do not start a second observer under the old identity.
5. If the new observer fails its startup checks, stop. Do not create another ID, delete anchors, or clear finalization markers to make it start; reconcile the source and target state first.

This rotates the **state-instance identity only**. It does not rotate the Ed25519 signing key or change the observer ID. The operation is owner-managed and should be tested on a disposable database before any real deployment. The PostgreSQL integration regression preserves both active and finalized runs, rejects rotation with a pending checkpoint, and confirms that the old identity cannot restart after rotation.

## What is guaranteed—and what is not

For this adapter, the declared surface is only `public.orders.*`, backed by the trigger-maintained `public.ghostcap_effect_audit`. The trigger increments a singleton `public.ghostcap_audit_clock` row in the same transaction as each audit insert. That row lock is held until commit, serializing watermark allocation in commit order so a later-committing transaction cannot reveal an audit entry behind a previously observed `BIGSERIAL` maximum. The observer persists the clock watermark at run start and after each verified call. A change outside a verified call makes the next call or finalization fail closed. The observer does not infer missing writes as harmless.

The finalization operation is serialized with the trigger on the singleton audit-clock row. A write that has already entered the trigger holds that row lock until commit; finalization waits, then sees the changed watermark and fails. A transaction that was opened earlier but reaches the trigger only after finalization obtains the lock, sees the durable marker for that run ID, and its write is rejected. The operation is therefore stronger than a read-only snapshot followed by an unrelated local write.

This is **not** a database-wide freeze. The marker blocks later writes tagged with the finalized run ID, but does not block a writer using a different run ID, a privileged administrator, disabled/replaced triggers, replication/maintenance paths, or writes outside `public.orders.*`. The orchestrator must still quiesce unrelated in-scope writers and protect schema ownership, trigger integrity, and the marker table. These residual boundaries remain independent-review questions.

The PostgreSQL finalization marker is the durable fence against a delayed same-run write and stores the snapshot, trace hash, database identity, timestamp, and completed-call count. The SQLite lifecycle record stores the signed receipt for ordinary observer restart/idempotence. SQLite is not tamper-proof against an attacker who can alter the observer host or its state volume; the in-flight checkpoint map remains process memory, so run one observer process for this adapter. A restart during a call loses that checkpoint and the run must not be treated as successfully finalized.

The app and observer run as separate processes in CI but under the same GitHub-hosted runner account. This is not isolation against host/root compromise. No payment provider, customer system, production database, or live refund is involved.

## Required tests

The PostgreSQL 16 integration suite covers:
- normal refund with signed per-call and run-finalization receipts;
- caller final-state tampering;
- invalid or missing per-call receipts;
- stale per-call snapshot after an unobserved pre-finalization write (finalization must fail and strict PASS must be false);
- idempotent finalization, trace mismatch, and calls after finalization;
- a delayed transaction tagged with the finalized run ID is rejected by the database trigger;
- a write already holding the audit-clock lock makes finalization wait and then fail closed after the watermark advances;
- a write after run start but before the first call;
- fabricated lookup result, over-refund, role privileges, trigger attribution, and checkpoint replay;
- durable global pending-checkpoint capacity across multiple observer instances sharing one SQLite state database;
- observer startup rejection of a non-inheriting `SET ROLE` membership that exposes UPDATE privileges;
- revocation of an active observer identity blocks startup and all four PostgreSQL lifecycle routines;
- planned state-instance rotation preserves active/finalized anchors and rejects a pending checkpoint;
- the SQLite capture-service test fixture creating a trace-bound test run-final receipt and rejecting missing or tampered per-call receipts.

A green test run is maintainer-run evidence for this bounded fixture. It is not an independent security review.
