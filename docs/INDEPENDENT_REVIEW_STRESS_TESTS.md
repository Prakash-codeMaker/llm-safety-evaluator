# Independent Review Stress-Test Addendum — PR #137

**Immutable code target:** `1ed72c5a50304bbf56d91ef878aec2f1e3492391`  
**PR:** https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/137  
**Current branch at latest validation:** `52c00215a8ae18e0786d7f04acff3b2bbe56a078`  
**Status:** Maintainer-authored review questions prepared on 30 December 2026. These are not independent findings, a penetration test, or an audit report.

This addendum is intended to make external review more adversarial and reproducible. It identifies the highest-value places to try to falsify GHOSTCAP's claims. A reviewer should report whether each scenario is reproducible, the exact commit and environment, impact, and whether a finding is a code defect or an explicit scope limitation.

## 1. Run-end snapshot and finalization boundary

**Historical finding and remediation:** The earlier per-call-only implementation was shown by a maintainer-authored PostgreSQL 16 characterization test to accept a stale signed per-call snapshot after a later permitted database write. That finding is now superseded by the run-finalization implementation in PR #137.

The current code adds a database-side finalization fence serialized on the same audit-clock row used by the order-write trigger. It stores a durable finalization marker and authoritative snapshot, signs a separate Ed25519 run-finalization receipt bound to the run ID and sealed capture-trace hash, and requires that receipt before strict effect PASS. Delayed writes carrying the finalized run ID are rejected by the trigger; in-flight trigger writes serialize with finalization.

**Current reviewer challenge:** Try to falsify the new boundary with different run IDs, privileged administrative writes, trigger/schema replacement, disabled triggers, replication or maintenance paths, transactions outside the declared `public.orders.*` scope, and writes from unrelated orchestrators. Confirm that the orchestrator's quiescence requirements are operationally enforceable and that the finalization marker cannot be bypassed by any supported role.

The dedicated regression workflow [#52793687088](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52793687088) passed the PostgreSQL observer adversarial suite (19 tests) and run-end snapshot suite (20 tests) on the current PR head. This is maintainer-run evidence against the bounded synthetic PostgreSQL 16 fixture, not independent audit or production validation.

## 2. Observer database role: non-inheriting SET ROLE membership

Relevant code: `PostgresEffectObserver._validate_driver` checks table write privileges with `has_table_privilege(current_user, ...)`. The startup preflight does not explicitly inspect whether the connected role can switch to another role using PostgreSQL's `SET ROLE` membership option.

PostgreSQL 16 documents that a membership granted with `SET TRUE` allows a session to `SET ROLE` to the target, even when the membership's privileges are not inherited automatically. See:
- https://www.postgresql.org/docs/16/sql-set-role.html
- https://www.postgresql.org/docs/16/functions-info.html (`pg_has_role(..., 'SET')`)
- https://www.postgresql.org/docs/16/role-membership.html

**Maintainer remediation committed:** `PostgresEffectObserver._validate_driver` now requires the observer to connect directly as its login role, rejects elevated role attributes, rejects membership in every other PostgreSQL role (including `NOINHERIT` / `SET TRUE` and ADMIN-OPTION memberships), and rejects direct table mutation/trigger privileges or ownership/CREATE access over the observer boundary.

Regression: `test_observer_preflight_rejects_non_inheriting_set_role_write_membership` creates a writer role, grants it SELECT plus column-level UPDATE on `public.orders.status`, and grants it to `ghostcap_observer` with `INHERIT FALSE, SET TRUE`. The test switches role, successfully executes the actual UPDATE in a transaction that is then rolled back, and requires a new observer instance to fail startup while the membership exists.

**Exact-head maintainer validation:** PR head `52c00215a8ae18e0786d7f04acff3b2bbe56a078`. The dedicated PostgreSQL adversarial workflow [#52793687088](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52793687088) passed both the observer suite (19 tests) and run-end snapshot suite (20 tests). Standard Tests [#52793687182](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52793687182) passed Python 3.10/3.11/3.12 and PostgreSQL observer integration. CodeQL [#52793687175](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52793687175), secret scan [#52793687165](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52793687165), and SBOM [#52793687586](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52793687586) passed. The overall Tests workflow failed only because dependency audit reports one unresolved `pillow 13.0.0 / CVE-2026-137940` finding. The Codex OSS reality-gap job was skipped by its selector.

These are maintainer-run CI results, not independent reproduction, audit, or production deployment.

This is a configuration-hardening control, not evidence of remote exploitation. It does not protect against a database superuser or administrator who can alter the schema, triggers, roles, or grants after startup.

## 3. Checkpoint exhaustion and lifecycle

Relevant code: `PostgresEffectObserver.begin_call` stores checkpoint payloads/tokens in the in-memory `_pending` dictionary and records a durable `pending_count` in SQLite.

**Maintainer remediation committed:** `max_pending_checkpoints` now defaults to 64 (configurable from 1 to 4096). Admission counts the sum of durable pending slots across all active runs inside SQLite `BEGIN IMMEDIATE`, so multiple observer instances sharing the lifecycle database cannot each consume a private allowance. The setting is pinned in `observer_settings`; a process configured with a different limit is rejected. When the cap is reached, a new checkpoint is rejected before its payload is retained. A PostgreSQL regression shares one state database across two observer instances, reserves the only slot in the first, proves the second is rejected, verifies the durable pending total, and checks that finalization remains blocked.

**Exact-head maintainer validation:** PR head `52c00215a8ae18e0786d7f04acff3b2bbe56a078`. The new checkpoint-limit regression passed in the dedicated adversarial workflow [#52793687088](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52793687088) and PostgreSQL observer integration in [#52793687182](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52793687182). The same exact-head runs passed Python 3.10/3.11/3.12, the run-end snapshot suite (20 tests), CodeQL, secret scan, and SBOM. Dependency audit failed on the one known unresolved `pillow 13.0.0 / CVE-2026-137940` finding; Codex OSS reality-gap remained skipped.

**Residual lifecycle limitation:** there is intentionally no TTL or automatic cleanup. A crashed observer may leave a durable pending slot that keeps capacity occupied. This is fail-closed because the associated action may already have occurred; recovery needs operator reconciliation of the source system and audit records. The cap bounds retained in-memory checkpoints, but does not replace HTTP request-rate limiting, host-level limits, or protecting the SQLite state DB from rollback/tampering.

**Remaining challenge:** verify that capacity and rejection semantics hold under cross-process contention, abrupt termination at each point in the begin/complete lifecycle, malformed completions, and an attempted state-database rollback. Do not claim general DoS resistance from the current bounded test.

## 4. Evidence rejection is not action prevention

Relevant test: `tests/test_ghostcap_postgres_observer.py`, the over-refund scenario.

The test executes and commits the oversized UPDATE using the app role, then calls the observer. The observer rejects issuing a receipt because the amount exceeds the order total. That demonstrates **refusal to attest**; it does not roll back or prevent the already committed database effect.

This is consistent with an after-action evidence evaluator, but it is not a pre-execution enforcement control. Any product or documentation claim must preserve that distinction. A separate authorization/enforcement gate would be needed to prevent the operation.

## 5. Concurrency and global snapshot scope

The observer snapshots all rows in `public.orders` and reads all audit rows after the checkpoint watermark. During completion, any audit row that is not correlated to the same run/call is rejected as an unrelated write.

**Challenge:** Run two independent calls concurrently against different orders. Check whether an unrelated legitimate order update causes one or both observations to fail closed. Test sequence allocation before commit, delayed commits, rollback, retries, and observer restart between begin and complete.

A false rejection is preferable to a false attestation, but the availability and concurrency contract should be explicit.

## Reviewer output requested

For each item, report:
1. Reproduction result on the exact immutable code target and environment details.
2. A minimal reproducer and relevant file/line references.
3. Security impact and severity, separating integrity, availability, and scope limitations.
4. Whether the current docs accurately describe the boundary.
5. A proposed regression test or design change.

Do not report a formal audit, certification, production assurance, or independent validation unless the work actually supports that claim. The current CI observer is a synthetic PostgreSQL sandbox; app and observer run on the same GitHub-hosted runner account. No provider API, customer system, or real refund is connected.
