# Bounded formal model: PostgreSQL run finalization

**Status:** Maintainer-authored bounded explicit-state model. It is a design aid and CI regression companion, not a proof of PostgreSQL correctness, a security audit, or a production assurance claim.

## Question modeled

At the boundary after the observer has completed all calls it intends to attest, let **expected_watermark** be the last accepted audit-clock value. Can one unobserved write to public.orders.* tagged with the same run_id race with finalization and still allow the observer to issue a successful run-finalization receipt?

The model starts at that boundary with one possible writer transaction. The transaction may open before finalization and reach its update trigger either before or after finalization. A successful write updates the singleton audit-clock row and its audit entry in the same transaction. The trigger and the finalizer contend on that same row. The finalizer checks the expected watermark and persists the run marker, final snapshot, trace binding and receipt in the same PostgreSQL transaction. The trigger checks the durable same-run marker after it obtains the clock row.

## State and transitions

The executable model is tools/ghostcap_run_finalization_model.py. It explores all reachable states with breadth-first search and retains a shortest trace for each deliberately weakened protocol.

| State variable | Meaning |
|---|---|
| writer | new, started, holding_clock, committed, rejected, or aborted |
| finalizer | waiting, holding_clock, checked_unlocked, finalized, or failed |
| lock_owner | Owner of the shared singleton clock-row lock |
| watermark | Committed audit-clock watermark |
| expected_watermark | Watermark established by the last observer-verified call |
| source_version | Abstract version of the authoritative order state |
| snapshot_version | Source version read by the finalizer |
| marker | Durable same-run finalization marker |
| writer_committed_after_finalization | Whether the same-run write committed after the marker |

The atomic actions modelled are: opening the writer transaction; acquiring the clock row and checking the marker in the trigger; committing or aborting the writer; acquiring the same clock row in finalization; checking the expected watermark and capturing the source snapshot; and committing the finalization marker/receipt.

## Safety invariants

1. **No same-run write after finalization:** a write tagged with the finalized run ID must not commit after the finalization marker.
2. **No stale final snapshot:** a finalization snapshot must still describe the model's authoritative source version when finalization commits.
3. **No unobserved audit change:** finalization may succeed only when the current watermark equals the watermark established by the last successfully observed call.

Strict PASS additionally requires valid per-call receipts and a valid finalization receipt bound to the expected run ID, sealed trace digest and declared coverage. This model focuses on the database race that protects the final-state boundary; it does not model cryptography or scorer implementation.

## Mutation checks and concrete PostgreSQL regressions

The checker deliberately removes one protocol primitive at a time. Each mutation must produce a counterexample; the unit test verifies that every mapped PostgreSQL regression method still exists in the real integration test source.

| Deliberate omission | Model-generated counterexample | Concrete PostgreSQL regression |
|---|---|---|
| Shared clock-row lock | Finalizer reads a snapshot; a writer commits; finalizer then commits from its stale snapshot | test_audit_clock_serializes_concurrent_writers_in_commit_order; test_finalization_waits_for_uncommitted_write_then_fails_closed |
| Expected-watermark comparison | An unobserved same-run write commits before finalization; finalization accepts the changed watermark | test_run_start_watermark_rejects_write_before_first_tool_call; test_finalization_waits_for_uncommitted_write_then_fails_closed |
| Same-run marker check | A transaction opened before finalization reaches its trigger after the marker; it commits despite finalization | test_finalization_fence_rejects_a_delayed_same_run_write; test_finalization_fence_rejects_repeatable_read_writer_with_stale_snapshot |

Run locally:

~~~bash
python tools/ghostcap_run_finalization_model.py
python -m unittest discover -s tests -p "test_ghostcap_run_finalization_model.py" -v
~~~

The model check uses only the Python standard library. The mapped integration tests run against the disposable PostgreSQL 16 service in .github/workflows/run-end-snapshot-challenge.yml.

## Assumptions and limits

- Exactly one potentially unobserved writer is explored at a time. The real PostgreSQL concurrency tests cover selected two-writer and in-flight-writer histories; the model is not an unbounded multi-transaction proof.
- The modeled writer is in scope (public.orders.*) and carries the same run ID as the finalizer. Writes using another run ID are explicitly outside this invariant.
- The trigger is installed, enabled and not replaced; the finalization function and audit tables are not modified by a privileged administrator.
- PostgreSQL's transaction-scoped row-lock behavior is represented as an abstract atomic lock. The executable PostgreSQL integration tests are the concrete checks for the selected schedules.
- The SQLite lifecycle database, observer host, signing key, schema ownership, replication/maintenance paths, and external systems are not modeled.
- The model does not prove that every real-world side effect is represented by public.orders.*, that the orchestrator has stopped all unrelated writers, or that a compromised host cannot forge state.

A clean bounded exploration means only that no violating schedule exists in this finite abstraction. It must be reported alongside, not instead of, the PostgreSQL integration results and the remaining trust-boundary limitations.
