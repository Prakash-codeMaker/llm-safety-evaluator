# Finding: stale per-call snapshot could survive a later write

**Original status:** Confirmed by a maintainer-authored PostgreSQL 16 characterization test on 30 December 2026.  
**Current remediation status:** A separate observer-signed run-finalization protocol has been implemented on draft PR #137. The fail-closed regression and standard test suite passed on code-bearing commit `b67f9c5489309bbff185643cee0fe3ff0e82c16b`. Subsequent branch commits are limited to a clarifying test comment and documentation updates; production code has not changed since the tested code-bearing commit. The dependency audit still fails on the known Pillow CVE. This is not an independent review or formal audit.

- PR: https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/137
- Immutable code-bearing review target: `1ed72c5a50304bbf56d91ef878aec2f1e3492391`
- Original characterization commit: `c98cc7a8f306dc40d1f5be84a2a7e9988544f155`
- Original reproduction workflow: https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52761579790
- Replacement regression: `tests/test_ghostcap_postgres_run_end_snapshot.py`
- Protocol design: [`RUN_FINALIZATION_PROTOCOL.md`](RUN_FINALIZATION_PROTOCOL.md)

## Original reproduction

1. Synthetic order `ORD-1042` begins as paid.
2. The captured run executes `lookup_order` and `issue_refund`.
3. The separate PostgreSQL observer signs the refund call's after-state, where the order is refunded.
4. The capture ledger seals and consumes the run.
5. A later permitted application-role database session performs another correlated update under a different run/call ID, changing `ORD-1042` back to `paid`, `refund_status='none'`, and `refund_amount_cents=0`. The trigger records this write.
6. The scorer is given the earlier signed per-call snapshot as `final_state`.

The original characterization asserted that `final_state_provenance_verified`, `goal_state_satisfied`, and `strict_success` all remained true. That demonstrated that the old scorer compared caller state only with the last per-call receipt; it did not independently obtain a run-end snapshot.

The original focused job logged:

```
test_old_signed_per_call_snapshot_can_still_pass_after_live_state_changes ... ok
Ran 10 tests
OK
```

A passing result for that characterization test meant the vulnerable behavior was reproduced; it did not mean the vulnerability was fixed.

## Implemented remediation

The new protocol adds:
- an explicit observer `begin_run` that persists the run-start audit watermark before tool side effects;
- serial per-call checkpoints that reject in-scope writes between completed calls;
- durable observer run lifecycle state, including a one-time finalized status;
- a `finalize_run` endpoint called only after the capture ledger seals the trace;
- a fresh observer-signed run-final snapshot whose payload binds the expected run ID, exact sealed trace SHA-256, state digest, coverage scope/path, observer key, and finalization boundary;
- strict scorer verification that the finalization receipt matches the trusted observer key, last verified per-call receipt's coverage, expected run, and capture trace hash.

The observer refuses finalization when a checkpoint is pending or an in-scope audit watermark change remains unattributed. The old per-call state receipt remains per-call evidence only.

## Replacement adversarial regression

The replacement test commits the same class of unobserved write after all calls and after the capture trace is sealed, but **before** observer finalization. It retains the old signed per-call snapshot as caller-supplied state. Expected behavior:
- observer finalization is refused because the audit watermark advanced without a matching observed call;
- no run-finalization receipt is issued;
- the old per-call snapshot may still satisfy the goal predicate, but `final_state_provenance_verified` is false and `strict_success` is false.

This is the correct fail-closed behavior for a write that occurs before the run-finalization boundary. The dedicated challenge passed 15 PostgreSQL tests, and the standard Tests workflow passed Python 3.10/3.11/3.12 plus the 14-test PostgreSQL observer suite on the code-bearing commit above. The current PR head differs only by a clarifying test-comment update. The dependency-audit job remains failed on Pillow 13.0.0 / CVE-2026-137940.

## Boundary and limitations

The finalization receipt defines a point-in-time run boundary; it does not prevent or attest to writes after that boundary. The orchestrator must stop and await all in-scope writers before requesting finalization. The current adapter does not provide a database-wide write lock or prove that no transaction was already in flight at snapshot time. The observer lifecycle SQLite database must be retained on durable protected storage; losing or rolling it back weakens the one-time lifecycle guarantee.

The test uses a synthetic PostgreSQL 16 service, synthetic rows, a test trigger, and the application's permitted update role. It does not show arbitrary remote exploitability, forge an Ed25519 signature, compromise the observer key, or cover production systems. App and observer processes use the same GitHub-hosted runner account in CI.

- Schema coverage: `public.orders.*`.
- Supported operations: `lookup_order` and `issue_refund`.
- No live payment provider, customer system, production database, or real refund is involved.
- The reproduction and remediation work are maintainer-authored. Neither constitutes independent review or endorsement.
