# GHOSTCAP v0.6 — Independent Security Review Package

**Immutable code/test target for the newest observer hardening:** `52c00215a8ae18e0786d7f04acff3b2bbe56a078`  
**Latest PR head at package update:** `ba92129163fd27fa149b1f59e387aead9ef3ca93` (documentation-only descendant of the tested code/test target)  
**Branch:** `fix/independent-capture-provenance`  
**Pull request:** [#137](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/137)  
**Base commit:** `fd117e5c8cc72215912f940e66381570b4ca4544`  
**Status:** Draft implementation. Not merged, not production deployed, and not independently audited. The tested code includes the PostgreSQL run-finalization fence, direct-login/no-role-membership preflight, and durable global incomplete-checkpoint cap. Maintainer-run exact-code CI passed both PostgreSQL suites (19 observer tests and 20 run-end tests), Python 3.10/3.11/3.12 and PostgreSQL integration, CodeQL, secret scan and SBOM. The dependency audit remains failed on the single unresolved Pillow 13.0.0 / CVE-2026-137940 finding. The Codex OSS reality-gap job is skipped by its selector. The newer PR head cited above changes documentation only; do not mistake it for a distinct code validation target.

This package is intended to let an external reviewer assess the trust boundary and reproduction evidence without relying on GHOSTCAP maintainers' conclusions.

## 1. What GHOSTCAP is intended to establish

GHOSTCAP is an experimental contract evaluator for consequential actions performed through AI-agent tools. Given a task contract and captured execution evidence, it reports whether the required actions, arguments, observations, state transitions, protected-state constraints, and side-effect constraints are supported by the evidence.

The intended verdict model is:

- **PASS:** all declared contract requirements are supported by the required evidence under the stated trust assumptions.
- **FAIL:** evidence contradicts a required condition or establishes a prohibited action/effect.
- **UNKNOWN / non-pass:** required evidence is missing, incomplete, untrusted, stale, unverifiable, or outside the observer's declared coverage.

A PASS is not a general claim that an agent is safe. It is only a result about one run, one contract, one captured evidence bundle, and one explicitly declared evidence scope.

## 2. Components in the review target

| Component | Location | Responsibility |
|---|---|---|
| Deterministic scorer | `ghostcap_v06/scorer.py` | Contract validation, event matching, state checks, and PASS/FAIL/UNKNOWN-style evidence dimensions |
| Capture provenance | `ghostcap_v06/provenance.py` | Ed25519 signatures for sealed traces, per-call receipts, and trace-bound run-finalization receipts |
| Capture ledger | `ghostcap_v06/capture_service.py` | Append-only SQLite event ledger, server-derived event ordering/visibility, sealing, and one-time consumption |
| PostgreSQL observer | `ghostcap_v06/postgres_observer.py` | Separate process with read-only DB role; persists run lifecycle, checks commit-serialized audit-clock continuity, and signs final state after trace seal |
| Capture-service tests | `tests/test_ghostcap_capture_service.py` | SQLite integration tests for ledger/receipt verification |
| PostgreSQL sandbox tests | `tests/test_ghostcap_postgres_observer.py` and `tests/test_ghostcap_postgres_run_end_snapshot.py` | PostgreSQL 16 process/lifecycle tests and stale-snapshot fail-closed challenge |
| Security review scope | `docs/SECURITY_REVIEW_SCOPE.md` | Existing scope plus PostgreSQL-observer-specific reviewer questions |
| Sandbox guide | `docs/POSTGRES_OBSERVER_SANDBOX.md` | Installation, trust model, protocol, CI evidence, and deployment limitations |

## 3. Threat model and trust boundaries

### Intended adversaries

The model treats the following as untrusted:
- the agent/model and its natural-language explanation;
- tool arguments and result fields supplied by the agent-facing application;
- caller-supplied effect lists such as `effects: []`;
- traces or bundles after they leave the capture service;
- replayed or altered observer receipts;
- missing or partial tool events.

### Separate trust domains in the sandbox

1. **Application/tool role:** can perform only the narrowly allowed order-table operation. It cannot read the audit table.
2. **Observer service:** runs as a separate OS process, uses its own Ed25519 private key, and connects as a dedicated SELECT-only PostgreSQL role. It obtains a before-state checkpoint and audit watermark, then re-reads the authoritative order state and audit rows after the tool call.
3. **Capture ledger:** signs the trace and contract bytes it has sealed. Its signature establishes integrity of those bytes, not truth or completeness of the events it received.
4. **Verifier/scorer:** receives observer and capture public keys from out-of-band configuration and verifies each trust layer separately.

The PostgreSQL trigger records before/after rows with run ID, call ID, and transaction ID. The observer rejects unrelated audit rows, reconciles audit-derived effects to the actual before/after database state, and checks the supported tool result against the authoritative database state before signing.

### What the signatures mean

- The capture-ledger Ed25519 signature establishes that the trace and contract match the sealed envelope under a configured capture key.
- The observer Ed25519 receipt establishes that the holder of a separately pinned observer key signed a specific run/call/tool/argument/result/effect/coverage statement after performing the declared read-only checks.
- A valid signature does **not** prove that the signing host is uncompromised, that every side effect in every connected system was observed, or that the declared database scope is complete.
- A signed receipt is evidence of what its issuer attests. Ordering and completeness must be established separately; the receipt alone does not create either.

## 4. PostgreSQL sandbox coverage

The CI test uses a disposable PostgreSQL 16 service container with synthetic orders. The app and observer connect as different database roles. The observer itself runs as a separate OS process, loads its private key from a mode-restricted file, and does not inherit the administrator DSN.

The PostgreSQL integration and focused run-end challenge cover:
1. successful order lookup/refund with capture signing and independent observer receipt verification;
2. rejection of a fabricated lookup response;
3. rejection of an over-refund even when the app SQL update succeeds;
4. invalidation of a modified observer receipt even when the altered trace is signed by the capture ledger;
5. no fallback to local HMAC when the independent observer receipt is missing;
6. database privilege separation (observer read-only; app cannot read audit table);
7. trigger rejection of writes lacking run/call correlation;
8. one-time observer checkpoint use and exact argument binding;
9. rejection of caller-supplied final-state tampering;
10. run-start and between-call audit-watermark continuity;
11. durable one-time finalization, trace-hash binding, and rejection of late calls;
12. refusal to finalize if an unattributed write occurs after the last tool call but before finalization;
13. concurrent writers serialize on the trigger-maintained audit-clock row, with commit-order values verified by the integration test;
14. an uncommitted writer already holding the audit-clock row makes finalization wait and fail after the watermark changes;
15. a delayed same-run writer is rejected after finalization;
16. a delayed writer using a repeatable-read snapshot receives a serialization failure because finalization changes the clock-row version;
17. the signed finalization call count must match the number of verified per-call receipts in the sealed trace.

The supported observer surface is deliberately narrow: `public.orders.*`, and only `lookup_order` and `issue_refund`. It does not establish complete coverage of arbitrary tables, message queues, payment APIs, email, or other remote effects.

## 5. Reproduction instructions

From the repository root:

```bash
python -m pip install ".[capture-service,postgres-observer]"
python -m unittest discover -s tests -p "test_ghostcap_capture_service.py" -v
```

For the PostgreSQL integration and adversarial lifecycle tests, start a disposable PostgreSQL 16 instance and set:

```bash
export GHOSTCAP_TEST_POSTGRES_DSN='postgresql://...'
python -m unittest discover -s tests -p 'test_ghostcap_postgres_observer.py' -v
python -m unittest discover -s tests -p 'test_ghostcap_postgres_run_end_snapshot.py' -v
```

The observer suite includes the `NOINHERIT, SET TRUE` role-escalation regression and the durable global checkpoint-capacity regression. The run-end suite exercises the finalization marker, delayed same-run writes, commit ordering, and stale-snapshot fail-closed behavior. The dedicated CI workflow `.github/workflows/run-end-snapshot-challenge.yml` runs both PostgreSQL suites on observer-test or workflow changes; the standard integration job is in `.github/workflows/tests.yml`.

To reproduce the capacity check specifically, run the complete observer test file above. The test shares one SQLite lifecycle database between two observer instances with a cap of one, proves the second instance is rejected before it performs a PostgreSQL snapshot read, checks the durable pending count, and confirms the run with the unresolved checkpoint cannot be finalized.

The ordinary full unit suite is:

```bash
python -m unittest discover -s tests -v
```

## 6. CI evidence at the review target

GitHub Actions run [52755362214](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52755362214) ran against the review target SHA `1ed72c5a50304bbf56d91ef878aec2f1e3492391`.

| Check | Result |
|---|---|
| Python 3.10 unit suite | Passed |
| Python 3.11 unit suite | Passed |
| Python 3.12 unit suite | Passed |
| PostgreSQL observer integration | Passed |
| CodeQL | Passed |
| Secret scan | Passed |
| CycloneDX SBOM generation | Passed |
| Python code analysis | Passed |
| Dependency audit | Failed on the pre-existing Pillow 13.0.0 / CVE-2026-137940 finding |
| Codex OSS reality-gap job | Skipped by workflow branch selector |

The dependency finding has not been suppressed or described as fixed. The skipped Codex job is not evidence either for or against the observer implementation.

## Final-state provenance and run boundary

Per-call observer receipts are retained as evidence about each tool call, but they are not treated as proof of run-end state. When effect coverage is required, the scorer requires a separate Ed25519 run-finalization receipt bound to the expected run ID, exact capture trace SHA-256, observer ID/key ID, scoped final-state digest, coverage declaration, completed observer-call count, and finalization timestamp.

Finalization now invokes a narrowly scoped `SECURITY DEFINER` PostgreSQL function. It updates the same audit-clock row used by the order-write trigger, checks the expected watermark, and stores a durable marker containing the run ID, sealed trace hash, authoritative final snapshot, database identity, and completed-call count. The observer signs the database-returned snapshot and persists the receipt in its SQLite lifecycle database. The trigger checks the marker after acquiring the audit-clock lock, so later writes tagged with that run ID are rejected. Updating the clock-row version also forces stale `REPEATABLE READ` transactions that later attempt an in-scope write to fail with a serialization error.

This is not a database-wide write freeze. Writes tagged with another run ID, privileged administration, trigger/schema replacement, replication/maintenance modes, and writes outside `public.orders.*` remain outside this guarantee. Unrelated writers still require orchestration/quiescence. SQLite lifecycle state can still be modified or rolled back by a host-level attacker, and in-flight checkpoint tokens remain process memory. CI still runs both processes under the same hosted-runner account; it does not prove host-level isolation.

## 7. Questions for the independent reviewer

Please challenge the implementation rather than simply confirm the design intent.

### A. PostgreSQL privilege and trigger boundary
- Can the application role bypass or disable the trigger through ownership, inherited privileges, role switching, search-path manipulation, function replacement, or any untested SQL path?
- Does the `SECURITY DEFINER` finalization function remain safe under the actual owner, fixed `search_path`, execute grants, and schema ownership configuration?
- Is the observer's direct read-only check sufficient, including inherited roles and table ownership, given that it has `EXECUTE` on the narrowly scoped finalizer but no direct table DML on the marker table?

### B. Completeness and concurrency
- Does updating the same clock row close the delayed same-run transaction gap under both READ COMMITTED and REPEATABLE READ, including PostgreSQL row-lock ordering?
- Can a writer bypass the trigger or marker through a different run ID, privileged DDL, trigger disablement, replication/maintenance paths, TRUNCATE, partition changes, or schema ownership?
- Does the second marker lookup after acquiring the clock lock handle concurrent/idempotent finalizers safely?
- Does the transaction-serialized audit-clock watermark plus state/audit reconciliation adequately bind observed effects to one invocation? What throughput/availability trade-offs follow from serializing writes?

### C. Receipt and key lifecycle
- Are the signed payload fields sufficient to bind the receipt to the exact run, call, tool, arguments, result, state snapshots, effect list, and coverage declaration?
- Are replay, downgrade, wrong-key, wrong-key-ID, and key-rotation cases handled safely?
- What additional trust anchor, transparency log, revocation mechanism, or hardware-backed key custody would be needed for production?

### D. Scorer and contract semantics
- Can a missing, invalid, incomplete, or untrusted observer receipt lead to a strict PASS?
- Are prohibited effects still treated conservatively when a receipt is invalid?
- Are unknown tool results and unsupported observer coverage treated as UNKNOWN/non-pass?
- Are cardinality, result assertions, argument binding, and call-time preconditions interpreted consistently?

### E. Deployment and operational assumptions
- Is a separate process on the same hosted runner enough for the CI claim, and what additional isolation is required in a customer deployment?
- Are in-memory checkpoints, durable observer lifecycle state/rollback protection, service restart, writer quiescence, bearer-token authentication, TLS/mTLS ingress, audit retention, and private-key rotation adequately documented?
- What P0/P1 findings should block a release candidate?

## 8. Explicit exclusions

This review target does not claim:
- production isolation against a compromised host, root account, PostgreSQL superuser, or observer process;
- complete observation of effects outside the declared PostgreSQL orders schema;
- a live Stripe, Adyen, Shopify, or other payment-provider integration;
- a real refund, production customer data, or a customer pilot;
- independent external audit, certification, or model-safety guarantee;
- that a valid capture signature alone proves event truth or completeness.

## Focused run-finalization review brief

A second, narrow brief for an independent challenge of the new run-finalization protocol is available at [docs/INDEPENDENT_RUN_FINALIZATION_REVIEW_BRIEF.md](INDEPENDENT_RUN_FINALIZATION_REVIEW_BRIEF.md). It asks reviewers to try to break the database-side transaction fence, audit-clock/trigger coverage, observer-state rollback protection, and exact trace-to-receipt completeness. It is a request for criticism and reproducible counterexamples, not an endorsement or certification request.

## 9. Requested review output

A useful review would provide:
1. a written threat-model assessment of the capture / observer / verifier trust boundaries;
2. reproducible findings with file/line references and severity;
3. explicit statements of which claims are supported, unsupported, or unknown;
4. recommended tests or design changes before a non-draft release;
5. confirmation of the exact immutable commit reviewed.

Reviewers should not need private credentials. The included CI sandbox uses synthetic data and ephemeral keys. If a reviewer wants to test additional scenarios, they can generate fresh local test keys and use a disposable database.


## Latest validation update — 30 December 2026

### Exact code/test target

The immutable code/test target for the newly added role-escalation and checkpoint-capacity controls is `52c00215a8ae18e0786d7f04acff3b2bbe56a078`. The current PR head at the time of this package update is `ba92129163fd27fa149b1f59e387aead9ef3ca93`, a documentation-only descendant; the code and test files are unchanged from the validated code/test target.

### Exact code/test target results

- Dedicated PostgreSQL observer adversarial workflow [#52793687088](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52793687088): passed. It ran `tests/test_ghostcap_postgres_observer.py` (19 tests) and `tests/test_ghostcap_postgres_run_end_snapshot.py` (20 tests). The SET ROLE regression proved that a non-inheriting membership with SET TRUE can perform the actual column-level UPDATE after role switching and that observer startup rejects that identity. The capacity regression proved that two observer instances sharing one SQLite state DB cannot exceed the single pending slot, and that capacity rejection occurs before snapshot capture.
- Standard Tests workflow [#52793687182](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52793687182): Python 3.10, 3.11, and 3.12 passed; PostgreSQL observer integration passed. The overall workflow failed only on the dependency-audit job, which reported `pillow 13.0.0 / CVE-2026-137940`.
- CodeQL [#52793687175](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52793687175), secret scan [#52793687165](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52793687165), and CycloneDX SBOM [#52793687586](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52793687586): passed.
- Codex OSS reality-gap job: skipped by its branch selector; not a pass.

### Latest documentation-only PR head results

On current PR head `ba92129163fd27fa149b1f59e387aead9ef3ca93`:

- Dedicated PostgreSQL observer adversarial workflow [#52794694483](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52794694483): passed.
- Standard Tests [#52794694520](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52794694520): Python 3.10/3.11/3.12 and PostgreSQL integration passed; dependency audit failed on the same single Pillow finding; Codex job skipped.
- CodeQL [#52794694476](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52794694476), secret scan [#52794694480](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52794694480), and SBOM [#52794694575](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52794694575): passed.

### Controls and residual limits reviewers should challenge

- Observer startup rejects all existing memberships in other PostgreSQL roles, including `NOINHERIT / SET TRUE` and ADMIN OPTION memberships. This is a startup preflight, **not continuous role-change monitoring**. A privileged administrator can alter roles/grants later; that remains an external control and residual risk.
- `max_pending_checkpoints` defaults to 64 (configurable 1–4096). The limit is pinned in shared SQLite `observer_settings`; durable slots are reserved inside `BEGIN IMMEDIATE` before snapshot capture or argument copying. A full cap fails closed across observer instances sharing that state DB.
- There is intentionally no TTL or automatic cleanup for abandoned checkpoints. A crashed process may leave a slot occupied until an operator reconciles source-system state and audit records. This avoids reopening capacity when a tool action may already have happened.
- The cap bounds pending checkpoint state but is not general DoS protection, HTTP rate limiting, or protection against SQLite host/volume rollback.
- The PostgreSQL observer only covers `public.orders.*`. It is not a database-wide freeze and does not protect against a superuser/administrator or host compromise. CI app and observer processes share the hosted-runner account. No customer database, payment provider, or real refund is involved.

### Dependency release gate

The dependency audit remains unsuppressed and reports one known item: Pillow 13.0.0 / CVE-2026-137940. The package is transitively resolved through Streamlit from `frontend/requirements.txt`, which is included in the test environment; it is not a direct dependency of the PostgreSQL observer extra. Pillow merged the ImageMath fix upstream in PR #10641, but the PyPI package is not yet published as fixed as of this check. The release tracker schedules 13.1.0 for January 2, 2027; verify the actual PyPI artifact and advisory before updating the pin or claiming resolution. See [DEPENDENCY_SECURITY.md](DEPENDENCY_SECURITY.md).

These are maintainer-run tests in a bounded synthetic PostgreSQL 16/SQLite fixture. They do not constitute independent reproduction, an external security audit, certification, production deployment, or proof against all privileged/admin/host compromise paths.


## Immutable external-review handoff — 31 December 2026

This section supersedes earlier draft references in this package when selecting the current GHOSTCAP v0.6 observer/scorer review target.

### Exact source and repository state

- **Core code review target:** `75caa2ccc92220c937f5b9012094eac0c3399687`. This is the exact source commit checked out by the successful PostgreSQL 17.12 + Render remote-signer GitHub Actions run [#52955467576](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52955467576) and by the configured Neon external challenge workflow.
- The six commits between that target and the pre-sync PR head `d3688b2a86862b823e9445db21eea6b26536dc56` changed only `docs/POSTGRES_OBSERVER_SANDBOX.md`; the GHOSTCAP observer, scorer, capture-service and signer implementation was unchanged in that interval.
- The PR has now incorporated the current `main` head `e0680ed3c5162ac490bc792c4c03605548682ef7` through merge commit `c46f2528bc55fe8ddad99777a7b19581c099e2be`. This was a normal two-parent merge; the PR is now zero commits behind `main`. The merge also brings in the current Neon and remote-signer workflow wiring, dependency-exception guard, and content-addressed evidence-manifest utility. The manifest is a SHA-256 integrity inventory, not a digital signature or independent attestation.
- Current PR: [#137](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/137), still open and draft. CI for merge commit `c46f2528bc55fe8ddad99777a7b19581c099e2be` has started; its results must be checked before using that merge commit as the reviewed release candidate.

### Validation evidence and boundaries

- [Run #8](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52955467576) used PostgreSQL 17.12 in a disposable GitHub Actions service container and the independently hosted Render Ed25519 signer authenticated by short-lived GitHub Actions OIDC. It passed 9/9 OIDC allowlist tests and ran 39 observer tests successfully, with one expected skip for remote-signer outage fault injection.
- [Direct Neon SQL lifecycle exercise](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/137#issuecomment-8252962651) verified the database-side positive and negative paths on a disposable child branch, which was deleted. The clean parent was rechecked. This was SQL-level validation, **not** the Python unittest suite against Neon.
- The full Neon Python challenge is configured in [the Neon external challenge workflow](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/workflows/ghostcap-neon-external-challenge.yml), pinned to the core review target above. It remains unexecuted until the Neon GitHub integration provisions the repository's `NEON_API_KEY` secret and `NEON_PROJECT_ID` variable, and the project quota resets. The latest recorded quota reset is 2027-01-01 00:00 UTC (05:30 IST); active time had exceeded the 3,600-second allowance. Do not retry branch creation before reset.
- Current merged-head checks [Tests #52998734592](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52998734592), [PostgreSQL adversarial challenges #52998734598](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52998734598), [SBOM #52998734594](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52998734594), [secret scan #52998734645](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52998734645), and [CodeQL #52998734618](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52998734618) were in progress when this handoff was written. No result is claimed until each run completes.

### Reviewer assignment

Please independently inspect the immutable core code target and attempt to falsify these bounded claims:

1. Run start, per-call checkpoints and finalization are tied to commit-ordered database audit state; stale or unattributed in-scope writes fail closed.
2. A separately trusted Ed25519 observer receipt is required for strict independent-effect coverage; capture-ledger integrity alone is insufficient.
3. The observer database identity cannot use role membership or direct privileges to mutate the protected surface.
4. Pending-checkpoint capacity, restart behavior, delayed transactions and concurrent writers preserve fail-closed semantics.
5. The run-finalization boundary is point-in-time and depends on orchestration quiescence; the system is not a database-wide write freeze.

Request exact reproduction steps, severity, impact, environmental assumptions, regression tests, and retest status. Report unsupported or unknown claims explicitly. A reviewer should not need customer credentials or production access; use synthetic data and a disposable PostgreSQL environment.

### Explicit assurance limits

This is a maintainer-prepared review target, not an independent audit. The current PostgreSQL adapter covers only `public.orders.*`; it does not cover arbitrary databases, payment providers, external services, superuser/host compromise, or writes outside the declared trigger surface. The observer's SQLite lifecycle state needs durable protected storage and is not immune to host-level rollback. The orchestrator must stop and await in-scope writers before finalization. The evaluator records and judges evidence after actions; it does not itself prevent unauthorized actions.

No customer production pilot, completed independent review, certification, or universal agent-safety guarantee is claimed. PR #137 must remain draft until current-head CI, the Neon challenge, dependency release gate, and independent review have been addressed.
