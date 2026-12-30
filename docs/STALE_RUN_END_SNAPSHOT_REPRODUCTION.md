# Reproduced finding: stale per-call snapshot can survive a later write

**Status:** Confirmed by a maintainer-authored PostgreSQL 16 characterization test on 30 December 2026. This is not an independent review or formal audit.

- PR: https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/137
- Code-bearing review target: `1ed72c5a50304bbf56d91ef878aec2f1e3492391`
- Reproduction commit: `c98cc7a8f306dc40d1f5be84a2a7e9988544f155`
- Dedicated workflow: https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52761579790
- Test: `tests/test_ghostcap_postgres_run_end_snapshot.py`
- Dedicated job result: passed; 10 PostgreSQL observer tests ran across the original suite and this focused challenge.

## Exact reproduction

1. The synthetic order `ORD-1042` begins as paid.
2. The normal captured run executes `lookup_order` and `issue_refund`.
3. The separate PostgreSQL observer signs the refund call's after-state, in which the order is refunded.
4. The capture ledger seals and consumes the run.
5. After the run is consumed, a permitted application-role database session performs another correlated update, with a different run ID and call ID, changing `ORD-1042` back to `paid`, `refund_status='none'`, and `refund_amount_cents=0`. The PostgreSQL trigger records the write in the audit table.
6. The scorer is given the earlier signed per-call snapshot as its `final_state`.

The test asserts all of the following:
- the live PostgreSQL snapshot no longer equals the signed per-call snapshot;
- the live row is `paid`, while the signed snapshot says `refunded`;
- `final_state_provenance_verified` is still true;
- `goal_state_satisfied` is still true; and
- `strict_success` is still true.

The focused job log records:

```
test_old_signed_per_call_snapshot_can_still_pass_after_live_state_changes ... ok
Ran 10 tests
OK
```

## Interpretation

This confirms a stale-state false-PASS path **when the caller supplies the earlier signed per-call snapshot after the authoritative database has changed**. The current check proves that caller-supplied state matches the last verified per-call observer receipt. It does not independently query PostgreSQL at run finalization or bind a separate run-end snapshot.

The test does not show that an arbitrary remote attacker can write to the database. It uses the existing synthetic application's permitted update role, a test trigger, synthetic rows, and a PostgreSQL 16 CI service. It also does not forge an Ed25519 signature or compromise the observer key.

## Required remediation before stronger claims

A run-finalization protocol should obtain a fresh observer snapshot after the agent/tool run is closed, sign that snapshot under the observer trust root, bind it to the expected run ID and declared coverage, and require the verifier to compare the supplied final state with that run-finalization receipt. The contract must define the finalization boundary and behavior for writes that occur after it. Missing, stale, mismatched, or unavailable run-final evidence must fail closed / remain UNKNOWN.

The current per-call receipt check should remain as per-call evidence; it must not be described as run-end state verification.

## Scope and claim limits

- Synthetic PostgreSQL 16 only; scope is `public.orders.*`.
- Supported operations remain `lookup_order` and `issue_refund`.
- The trigger-maintained audit table records the later write, but the consumed run's trace and receipts do not include it.
- App and observer processes run under the same GitHub-hosted runner account.
- No live payment provider, customer system, production database, or real refund is involved.
- The reproduction is maintainer-run. It is useful evidence for an external reviewer to independently reproduce, but it is not an independent review.
