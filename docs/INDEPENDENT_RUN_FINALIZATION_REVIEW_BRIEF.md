# Independent review brief: GHOSTCAP run-finalization protocol

**Purpose:** Request adversarial technical review of the run-finalization trust boundary. This is a request for criticism and reproduction, not endorsement, certification, or a general project review.

## Exact review target

- Repository: https://github.com/Prakash-codeMaker/llm-safety-evaluator
- PR #137 (open, draft, unmerged): https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/137
- Immutable code-bearing commit: `b67f9c5489309bbff185643cee0fe3ff0e82c16b`
- Current branch head: `26c0dc18660a0faada64c2b11219a34a3d20358b` (follow-up changes are documentation-only; the tested code-bearing revision above is unchanged)
- Protocol: [RUN_FINALIZATION_PROTOCOL.md](RUN_FINALIZATION_PROTOCOL.md)
- Full review package: [INDEPENDENT_REVIEW_PACKAGE.md](INDEPENDENT_REVIEW_PACKAGE.md)
- Original finding and corrected regression: [STALE_RUN_END_SNAPSHOT_REPRODUCTION.md](STALE_RUN_END_SNAPSHOT_REPRODUCTION.md)

## What changed

The original implementation treated the last signed per-call observer snapshot as if it proved the run-end database state. A maintainer-authored PostgreSQL 16 reproduction showed that a later permitted database write could change the live order after the last tool call while the scorer still accepted the older snapshot as strict PASS.

The remediation adds an observer run lifecycle, commit-serialized audit watermark, persisted pending-call count, and a separate Ed25519 run-finalization receipt bound to the capture ledger's sealed trace hash, run ID, observer key, state digest, database identity, coverage declaration, audit watermark, and completed-call count. Strict scoring now requires both valid per-call receipts and the run-finalization receipt. The old per-call-only route is no longer sufficient for strict effect PASS.

## Focused review questions

1. **Finalization TOCTOU:** Can a transaction that began before finalization but commits after the observer's repeatable-read snapshot evade the audit watermark check and leave strict PASS based on a state that was not the actual state at the evaluation boundary? What transaction barrier, writer-quiescence protocol, advisory lock, or database-side finalization gate would be required?
2. **Audit-clock correctness:** Does the singleton clock row, updated by the trigger in the same transaction as the audit row and locked until commit, genuinely serialize all relevant commits? Can any supported PostgreSQL path bypass the trigger, clock, or audit insert (e.g. privileged DDL, disabled triggers, replication/maintenance modes, partition operations, TRUNCATE, role membership, or a second write path)?
3. **Observer-state rollback:** Does the SQLite lifecycle database and durable pending-call counter adequately prevent replay/finalization after process restart? What should happen if the state volume is restored from a stale snapshot, cloned, lost, or modified by a host-level attacker?
4. **Trace-to-receipt completeness:** Is matching the observer's signed completed-call count to the number of verified per-call receipts in the sealed trace sufficient, or must the finalization object bind the exact set/order of call IDs and their receipt digests?
5. **Trust and deployment boundary:** Are the trusted key pins, separate database role, observer process, capture ledger, and verifier sufficiently separated for the claims made? Which claims must remain UNKNOWN until the observer runs under a distinct service identity or host?

A useful outcome would be even one independently reproduced counterexample, a precise false-PASS hypothesis with steps, or a short written assessment identifying assumptions that need to be enforced rather than documented.

## Existing maintainer-run validation

- Dedicated run-end PostgreSQL challenge: [workflow #52780425057](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52780425057) — 15 tests passed, including the stale-snapshot challenge, concurrent writer ordering, incomplete-call restart protection, and receipt-count validation.
- Standard tests: [workflow #52780425002](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52780425002) — Python 3.10, 3.11, and 3.12 passed; PostgreSQL observer integration passed (14 tests). The overall workflow remains failed because the dependency-audit job reports Pillow 13.0.0 / CVE-2026-137940.
- CodeQL: [#52780424918](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52780424918) passed.
- Secret scan: [#52780424951](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52780424951) passed.
- SBOM: [#52780424799](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52780424799) passed.
- The Codex OSS reality-gap job was skipped by its workflow selector.

These are maintainer-run tests in a synthetic PostgreSQL 16/SQLite environment, not an independent audit. The adapter observes only `public.orders.*`; it does not lock PostgreSQL or prevent writes after finalization. The orchestrator must quiesce all in-scope writers and ensure no transaction is already in flight. CI runs the application and observer processes under the same hosted-runner account. No live payment provider, customer system, or production database is connected.

## Request boundaries

No private credentials or customer data are needed. The repository and test data are public/synthetic. A reviewer can decline, suggest another suitable reviewer, or focus on only one of the questions above. No endorsement or public statement is requested.
