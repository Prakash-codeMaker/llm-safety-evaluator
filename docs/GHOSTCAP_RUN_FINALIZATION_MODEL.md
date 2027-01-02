# Bounded formal model: PostgreSQL run finalization

**Status:** Maintainer-authored bounded explicit-state model. It is a design aid and CI regression companion, not a proof of PostgreSQL correctness, a security audit, or a production assurance claim.

## Question modeled

At the boundary after the observer has completed all calls it intends to attest, let **expected_watermark** be the last accepted audit-clock value. Can up to three unobserved writes to `public.orders.*`, each tagged with the same `run_id`, race with finalization and still allow the observer to issue a successful run-finalization receipt?

The model starts at that boundary with three possible writer transactions. All three can open before finalization; each can contend for the same transaction-scoped audit-clock row lock. A successful write updates the singleton audit-clock row and its audit entry in the same transaction. The trigger must acquire the clock-row lock before checking the durable same-run finalization marker. The finalizer acquires that same row lock, checks the expected watermark, captures the authoritative snapshot and persists the run marker and receipt in the same PostgreSQL transaction.

## State and transitions

The executable model is `tools/ghostcap_run_finalization_model.py`. It explores all reachable states with breadth-first search and retains a shortest trace for each deliberately weakened protocol.

| State variable | Meaning |
|---|---|
| `writers` | Three independent writer states: `new`, `started`, `checked_before_lock`, `holding_clock`, `committed`, `rejected` or `aborted` |
| `finalizer` | `waiting`, `holding_clock`, `checked_unlocked`, `finalized` or `failed` |
| `lock_owner` | Owner of the shared singleton clock-row lock (`writer:0`, `writer:1`, `writer:2`, `finalizer` or none) |
| `watermark` | Committed audit-clock watermark |
| `expected_watermark` | Watermark established by the last observer-verified call |
| `source_version` | Abstract version of the authoritative order state |
| `snapshot_version` | Source version read by the finalizer |
| `marker` | Durable same-run finalization marker |
| `writer_committed_after_finalization` | Per-writer indication of a same-run commit after the marker |

The modeled schedules include all three writers opening before lock acquisition, each writer winning the lock, the other writers waiting, finalization competing for the lock, writer commit or abort, and delayed same-run trigger execution after finalization. In the correct protocol, each trigger checks the marker only after acquiring the shared clock-row lock.

## Safety invariants

1. **No same-run write after finalization:** a write tagged with the finalized run ID must not commit after the finalization marker.
2. **No stale final snapshot:** a finalization snapshot must still describe the model's authoritative source version when finalization commits.
3. **No unobserved audit change:** finalization may succeed only when the current watermark equals the watermark established by the last successfully observed call.

Strict PASS additionally requires valid per-call receipts and a valid finalization receipt bound to the expected run ID, sealed trace digest and declared coverage. This model focuses on the database race that protects the final-state boundary; it does not model cryptography or scorer implementation.

## Mutation checks and concrete PostgreSQL regressions

The checker deliberately removes one protocol primitive or changes one critical ordering at a time. Each mutation must produce a counterexample; unit tests verify that mapped PostgreSQL regression methods exist.

| Deliberate omission or ordering fault | Model-generated counterexample | Concrete PostgreSQL regression |
|---|---|---|
| Shared clock-row lock in finalization | Finalizer captures an unlocked snapshot; a writer commits; finalizer then persists the stale snapshot | `test_audit_clock_serializes_concurrent_writers_in_commit_order`; `test_finalization_waits_for_uncommitted_write_then_fails_closed` |
| Expected-watermark comparison | An unobserved writer commits before finalization; finalization accepts the changed watermark | `test_run_start_watermark_rejects_write_before_first_tool_call`; `test_finalization_waits_for_uncommitted_write_then_fails_closed` |
| Same-run marker check omitted | A transaction opened before finalization reaches its trigger after the marker; it commits despite finalization | `test_finalization_fence_rejects_a_delayed_same_run_write`; `test_finalization_fence_rejects_repeatable_read_writer_with_stale_snapshot` |
| Marker checked before acquiring the clock lock | Writer observes no marker, waits for the lock, then commits after finalization without rechecking | `test_write_trigger_locks_clock_before_marker_check`; `test_finalization_fence_rejects_a_delayed_same_run_write` |

The two PostgreSQL function-order tests inspect `pg_get_functiondef` from the running disposable database fixture. They verify that the installed write trigger locks the audit clock before checking the marker, and that the finalizer locks the clock before the watermark check, state snapshot and marker insert. A separate privilege-boundary regression inspects `pg_proc` and verifies the finalizer is `SECURITY DEFINER`, uses the fixed `pg_catalog, public` search path, grants execution to `ghostcap_observer`, denies it to `ghostcap_app`, rejects a direct application-role call, and accepts a call authenticated as the observer role.

Run locally:

```bash
python tools/ghostcap_run_finalization_model.py
python -m unittest discover -s tests -p "test_ghostcap_run_finalization_model.py" -v
python -m unittest discover -s tests -p "test_ghostcap_postgres_observer.py" -v
```

The model check uses only the Python standard library. The PostgreSQL tests run against the disposable PostgreSQL 16 service in `.github/workflows/run-end-snapshot-challenge.yml`.

## Assumptions and limits

- Exactly three potentially unobserved writer transactions are explored. This is a finite interleaving bound, not an unbounded multi-transaction proof.
- All three writers are in scope (`public.orders.*`) and carry the same run ID as the finalizer. Writes using another run ID are explicitly outside this invariant.
- The trigger is installed, enabled and not replaced; the finalization function and audit tables are not modified by a privileged administrator.
- PostgreSQL's transaction-scoped row-lock behavior is represented as an abstract atomic lock. Function-order tests inspect the fixture's installed SQL, and integration tests exercise selected schedules.
- The model does not encode PostgreSQL isolation levels, the full trigger/function SQL, or every possible transaction scheduling behavior. It is not a PostgreSQL semantics model checker.
- The SQLite lifecycle database, observer host, signing key, schema ownership, replication/maintenance paths, and external systems are not modeled.
- The model does not prove that every real-world side effect is represented by `public.orders.*`, that the orchestrator has stopped all unrelated writers, or that a compromised host cannot forge state.

A clean bounded exploration means only that no violating schedule exists in this finite three-writer abstraction. It must be reported alongside, not instead of, the PostgreSQL integration results and the remaining trust-boundary limitations.
