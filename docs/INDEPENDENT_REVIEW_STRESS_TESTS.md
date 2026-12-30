# Independent Review Stress-Test Addendum — PR #137

**Immutable code target:** `1ed72c5a50304bbf56d91ef878aec2f1e3492391`  
**PR:** https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/137  
**Current branch at preparation:** `6472e399f7cab52af4d8135ee3b1ca79375aecce`  
**Status:** Maintainer-authored review questions prepared on 30 December 2026. These are not independent findings, a penetration test, or an audit report.

This addendum is intended to make external review more adversarial and reproducible. It identifies the highest-value places to try to falsify GHOSTCAP's claims. A reviewer should report whether each scenario is reproducible, the exact commit and environment, impact, and whether a finding is a code defect or an explicit scope limitation.

## 1. Highest priority: per-call snapshot versus actual run-end state

Relevant code:
- `ghostcap_v06/postgres_observer.py`: `PostgresEffectObserver.complete_call` obtains a repeatable-read read-only snapshot and reconciles audit rows after the per-call watermark.
- `ghostcap_v06/capture_service.py`: `score_consumed_evidence` verifies the capture signature, calls the scorer, then compares the caller-supplied `final_state` subtree with the last verified observer receipt's `state_after_sha256`.

The verifier currently checks that the supplied `orders` subtree matches the **last signed per-call observer snapshot**. It does not request a new authoritative PostgreSQL snapshot at run consumption or scoring time.

**Challenge:** Complete a valid refund call and obtain its signed receipt. Then, before scoring, perform a second permitted application-role update to the same order using a different call ID, without adding a corresponding tool call/observer receipt to the captured trace. Submit the earlier observer-signed `state_after` snapshot as the scorer's `final_state`. Determine whether the old receipt still matches the supplied snapshot and whether a contract requiring the refunded state can receive strict PASS while the live database has moved on.

This is a high-priority verification question, not a claim that the exploit has already been reproduced. If reproducible, the receipt currently proves a state at a particular per-call observation point, not necessarily the database state at the end of the agent run. A run-final observer operation or an explicit narrowing of the claim may be required.

## 2. Observer database role: non-inheriting SET ROLE membership

Relevant code: `PostgresEffectObserver._validate_driver` checks table write privileges with `has_table_privilege(current_user, ...)`. The startup preflight does not explicitly inspect whether the connected role can switch to another role using PostgreSQL's `SET ROLE` membership option.

PostgreSQL 16 documents that a membership granted with `SET TRUE` allows a session to `SET ROLE` to the target, even when the membership's privileges are not inherited automatically. See:
- https://www.postgresql.org/docs/16/sql-set-role.html
- https://www.postgresql.org/docs/16/functions-info.html (`pg_has_role(..., 'SET')`)
- https://www.postgresql.org/docs/16/role-membership.html

**Maintainer remediation committed:** `PostgresEffectObserver._validate_driver` now requires the observer to connect directly as its login role, rejects elevated role attributes, rejects membership in every other PostgreSQL role (including `NOINHERIT` / `SET TRUE` and ADMIN-OPTION memberships), and rejects direct table mutation/trigger privileges or ownership/CREATE access over the observer boundary.

Regression: `test_observer_preflight_rejects_non_inheriting_set_role_write_membership` creates a writer role, grants it SELECT plus column-level UPDATE on `public.orders.status`, and grants it to `ghostcap_observer` with `INHERIT FALSE, SET TRUE`. The test switches role, successfully executes the actual UPDATE in a transaction that is then rolled back, and requires a new observer instance to fail startup while the membership exists.

**Exact-head maintainer validation:** commit `b8c278bbdfedc93638fababdbc473363bcc9e981`. Dedicated run-end challenge [#52792091735](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52792091735) passed (19 PostgreSQL tests); standard Tests [#52792091559](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52792091559) passed Python 3.10/3.11/3.12 and PostgreSQL observer integration. CodeQL [#52792091476](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52792091476), secret scan [#52792091432](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52792091432), and SBOM [#52792091377](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52792091377) passed. The overall Tests workflow remains failed only because dependency audit reports one unresolved `pillow 13.0.0 / CVE-2026-137940` finding. The Codex OSS reality-gap job was skipped by its selector.

These are maintainer-run CI results, not independent reproduction, audit, or production deployment.

This is a configuration-hardening control, not evidence of remote exploitation. It does not protect against a database superuser or administrator who can alter the schema, triggers, roles, or grants after startup.

## 3. Checkpoint exhaustion and lifecycle

Relevant code: `PostgresEffectObserver.begin_call` stores checkpoint payloads/tokens in the in-memory `_pending` dictionary and records a durable `pending_count` in SQLite.

**Maintainer remediation committed:** `max_pending_checkpoints` now defaults to 64 (configurable from 1 to 4096). Admission counts the sum of durable pending slots across all active runs inside SQLite `BEGIN IMMEDIATE`, so multiple observer instances sharing the lifecycle database cannot each consume a private allowance. The setting is pinned in `observer_settings`; a process configured with a different limit is rejected. When the cap is reached, a new checkpoint is rejected before its payload is retained. A PostgreSQL regression shares one state database across two observer instances, reserves the only slot in the first, proves the second is rejected, verifies the durable pending total, and checks that finalization remains blocked.

**Exact code/test head:** `268e2042637c14824799dba09a52dd7edab75091`. CI is pending.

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
