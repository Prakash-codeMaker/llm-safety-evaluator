# GHOSTCAP v0.6 — Independent Security Review Package

**Review target:** Current PR #137 branch head (see GitHub PR for the immutable SHA)  
**Branch:** `fix/independent-capture-provenance`  
**Pull request:** [#137](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/137)  
**Base commit:** `fd117e5c8cc72215912f940e66381570b4ca4544`  
**Status:** Draft implementation. Not merged, not production deployed, and not independently audited. The current branch adds a database-side run-finalization fence and adversarial race regressions. Latest code validation is running on the current PR head; pending CI is not a pass. The dependency audit still flags Pillow 13.0.0 / CVE-2026-137940 in the declared frontend dependency tree. The Codex OSS reality-gap job is skipped by its branch selector. Update this package with the exact tested head and completed CI links before any non-draft release.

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

For the PostgreSQL integration test, start a disposable PostgreSQL 16 instance and set:

```bash
export GHOSTCAP_TEST_POSTGRES_DSN='postgresql://...'
python -m unittest discover -s tests -p 'test_ghostcap_postgres_observer.py' -v
```

The CI definition is in `.github/workflows/tests.yml` under `postgres-observer-integration`.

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

The current code-bearing revision with the PostgreSQL database-side finalization fence and the restored frontend test dependencies is `2defcb731c0181fc8e4d1403772336a6aa37499a`. The latest PR head is `891e42d4eff782e538c21f6bf23fa7ec274306fb`; changes after the code-bearing revision are documentation-only.

Exact code-bearing revision validation:
- Tests workflow [#52789584856](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52789584856): Python 3.10, 3.11, 3.12 all passed; PostgreSQL observer integration passed. Dependency audit failed on the single unresolved Pillow 13.0.0 / CVE-2026-137940 finding. Codex OSS reality-gap job skipped by selector.
- Dedicated run-end challenge [#52789584861](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52789584861): passed, including delayed same-run writes, REPEATABLE READ stale-snapshot writes, and a writer already holding the audit-clock lock.
- CodeQL [#52789584969](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52789584969), secret scan [#52789584940](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52789584940), and SBOM [#52789584986](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52789584986): passed.

The same complete code-bearing suite was also rerun against the latest documentation-only head [#52789713930](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52789713930): Python 3.10/3.11/3.12 and PostgreSQL observer integration passed; dependency audit failed on the same Pillow finding. Its run-end challenge [#52789713898](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52789713898), SBOM [#52789713927](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52789713927), CodeQL [#52789714064](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52789714064), and secret scan [#52789713863](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52789713863) passed.


The subsequent documentation-only branch head `85f9f40fb7299d0b82a2dbdae188022134196a19` also completed validation:
- Tests [#52790045915](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52790045915): Python 3.10/3.11/3.12 and PostgreSQL observer integration passed; dependency audit again failed only on Pillow 13.0.0 / CVE-2026-137940; Codex job skipped.
- Run-end challenge [#52790045947](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52790045947), CodeQL [#52790045771](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52790045771), SBOM [#52790045823](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52790045823), and secret scan [#52790046227](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52790046227): passed.

No dependency finding was suppressed. The Pillow item remains a release blocker until an upstream patched release is available and the full dependency audit confirms it. The skipped Codex job is not counted as a pass. These are maintainer-run tests in the bounded synthetic PostgreSQL 16/SQLite fixture, not an independent review or production certification.
