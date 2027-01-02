# Independent review brief: GHOSTCAP run-finalization protocol

**Purpose:** Request adversarial technical review of the run-finalization trust boundary. This is a request for criticism and reproduction, not endorsement, certification, or a general project review.

## Exact review target

- Repository: https://github.com/Prakash-codeMaker/llm-safety-evaluator
- PR #137 (open, draft, unmerged): https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/137
- Immutable code/test target for the newest observer security controls: `52c00215a8ae18e0786d7f04acff3b2bbe56a078`.
- Latest PR head when this brief was refreshed: `92eac26a7e890c6cea4460c38a91a27177a64305` (documentation-only descendant of the tested code target).
- Branch: `fix/independent-capture-provenance`; PR remains open, draft, and unmerged. Review the exact immutable commit above for the new controls; distinguish it from the original earlier target and the current documentation-only PR head.
- Protocol: [RUN_FINALIZATION_PROTOCOL.md](RUN_FINALIZATION_PROTOCOL.md)
- Full review package: [INDEPENDENT_REVIEW_PACKAGE.md](INDEPENDENT_REVIEW_PACKAGE.md)
- Original finding and corrected regression: [STALE_RUN_END_SNAPSHOT_REPRODUCTION.md](STALE_RUN_END_SNAPSHOT_REPRODUCTION.md)

## What changed

The original implementation treated the last signed per-call observer snapshot as if it proved the run-end database state. A maintainer-authored PostgreSQL 16 reproduction showed that a later permitted database write could change the live order after the last tool call while the scorer still accepted the older snapshot as strict PASS.

The remediation includes an observer run lifecycle, commit-serialized audit watermark, persisted pending-call count, and a separate Ed25519 run-finalization receipt bound to the capture ledger's sealed trace hash, run ID, observer key, state digest, database identity, coverage declaration, audit watermark, and completed-call count. The latest hardening adds a database-side finalization marker: a narrowly scoped `SECURITY DEFINER` function acquires the same audit-clock row lock as the write trigger, verifies the watermark, and stores the exact snapshot/trace/count. The trigger rejects delayed writes carrying that finalized run ID. Strict scoring still requires both valid per-call receipts and the run-finalization receipt.

## Focused review questions

1. **Finalization TOCTOU:** Do the finalization procedure and trigger truly serialize with every supported `public.orders.*` write? Can a transaction acquire the order row before the finalizer but reach the audit-clock trigger after it, and does the post-lock marker check reject it? Can any supported write path avoid the audit clock or marker?
2. **Audit-clock correctness:** Does the singleton clock row, updated by the trigger in the same transaction as the audit row and locked until commit, genuinely serialize all relevant commits? Can any supported PostgreSQL path bypass the trigger, clock, or audit insert (e.g. privileged DDL, disabled triggers, replication/maintenance modes, partition operations, TRUNCATE, role membership, or a second write path)?
3. **Observer-state rollback:** Does the SQLite lifecycle database and durable pending-call counter adequately prevent replay/finalization after process restart? What should happen if the state volume is restored from a stale snapshot, cloned, lost, or modified by a host-level attacker?
4. **Trace-to-receipt completeness:** Is matching the observer's signed completed-call count to the number of verified per-call receipts in the sealed trace sufficient, or must the finalization object bind the exact set/order of call IDs and their receipt digests?
5. **Trust and deployment boundary:** Are the trusted key pins, separate database role, observer process, capture ledger, and verifier sufficiently separated for the claims made? Which claims must remain UNKNOWN until the observer runs under a distinct service identity or host?
6. **PostgreSQL role membership:** The startup preflight rejects all pre-existing observer-role memberships, including `NOINHERIT, SET TRUE` and ADMIN OPTION. Can any supported grant/role-change path after startup expand the observer's effective authority? Confirm that the docs correctly state this is startup-only validation, not continuous role-change monitoring.
7. **Checkpoint exhaustion and restart:** The durable global pending cap defaults to 64 (configurable 1–4096), is pinned in shared SQLite state, and reserves capacity before snapshot capture. Can concurrent processes sharing the state DB exceed the cap? What happens after a crash at every begin/complete boundary, SQLite rollback, or malformed completion? The design intentionally does not expire abandoned slots automatically; assess recovery and availability consequences.

A useful outcome would be even one independently reproduced counterexample, a precise false-PASS hypothesis with steps, or a short written assessment identifying assumptions that need to be enforced rather than documented.

## Exact-head maintainer-run validation

Tested code/test head: `52c00215a8ae18e0786d7f04acff3b2bbe56a078`.

- Dedicated PostgreSQL observer adversarial workflow [#52793687088](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52793687088): passed both suites, 19 observer tests and 20 run-end snapshot tests. This includes the actual `SET ROLE` column-level UPDATE proof and observer-startup rejection, plus the two-instance durable pending-capacity proof.
- Standard Tests [#52793687182](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52793687182): Python 3.10/3.11/3.12 and PostgreSQL observer integration passed. Overall workflow failed only on the dependency audit, which reported one unresolved `pillow 13.0.0 / CVE-2026-137940` finding.
- CodeQL [#52793687175](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52793687175), secret scan [#52793687165](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52793687165), and SBOM [#52793687586](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52793687586): passed.
- The Codex OSS reality-gap job was skipped by its workflow selector; not a pass.

The dedicated adversarial workflow was rerun on the then-current documentation-only PR head `ba92129163fd27fa149b1f59e387aead9ef3ca93` and passed both suites: [#52794694483](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52794694483). Its standard Tests [#52794694520](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52794694520) passed Python 3.10/3.11/3.12 and PostgreSQL integration, with the same single Pillow audit finding. CodeQL [#52794694476](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52794694476), secret scan [#52794694480](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52794694480), and SBOM [#52794694575](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52794694575) passed.

These are maintainer-run tests in a synthetic PostgreSQL 16/SQLite environment, not independent reproduction or audit. The adapter observes only `public.orders.*`. The database fence blocks writes tagged with the finalized run ID and serializes with the audit trigger, but it is not a database-wide freeze: other run IDs, privileged administration, trigger/schema changes, and out-of-scope writes remain outside the claim. The role preflight checks current state at startup only and cannot prevent later privileged changes. The checkpoint cap is not general DoS protection; there is no automatic expiry, so crashed pending slots require operator reconciliation. SQLite state can be rolled back by a host-level attacker. CI runs app and observer processes under the same hosted-runner account. No live payment provider, customer system, or production database is connected.

## Request boundaries

No private credentials or customer data are needed. The repository and test data are public/synthetic. A reviewer can decline, suggest another suitable reviewer, or focus on only one of the questions above. No endorsement or public statement is requested.
