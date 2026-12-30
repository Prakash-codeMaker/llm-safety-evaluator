# GHOSTCAP v0.6 — Independent Security Review Package

**Review target:** `1ed72c5a50304bbf56d91ef878aec2f1e3492391`  
**Branch:** `fix/independent-capture-provenance`  
**Pull request:** [#137](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/137)  
**Base commit:** `fd117e5c8cc72215912f940e66381570b4ca4544`  
**Status:** Draft implementation. Not merged, not production deployed, and not independently audited. The latest documentation-updated branch head is `4889f0ab05a351322dd2aab06fc7b7e94feb9710`. Its Tests run [#52756250486](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52756250486) passed Python 3.10/3.11/3.12 and all nine PostgreSQL observer tests. CodeQL [#52756250494](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52756250494), secret scan [#52756250597](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52756250597), and SBOM [#52756250546](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52756250546) passed. The dependency audit failed on Pillow 13.0.0 / CVE-2026-137940. The Codex OSS reality-gap job was skipped by its branch selector.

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
| Capture provenance | `ghostcap_v06/provenance.py` | Ed25519 signatures for sealed traces and per-call external observer receipts |
| Capture ledger | `ghostcap_v06/capture_service.py` | Append-only SQLite event ledger, server-derived event ordering/visibility, sealing, and one-time consumption |
| PostgreSQL observer | `ghostcap_v06/postgres_observer.py` | Separate process with read-only DB role; independently checks order state and trigger-maintained audit rows before signing |
| Capture-service tests | `tests/test_ghostcap_capture_service.py` | SQLite integration tests for ledger/receipt verification |
| PostgreSQL sandbox tests | `tests/test_ghostcap_postgres_observer.py` | Separate-process PostgreSQL 16 integration tests |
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

The nine integration cases cover:
1. successful order lookup/refund with capture signing and independent observer receipt verification;
2. rejection of a fabricated lookup response;
3. rejection of an over-refund even when the app SQL update succeeds;
4. invalidation of a modified observer receipt even when the altered trace is signed by the capture ledger;
5. no fallback to local HMAC when the independent observer receipt is missing;
6. database privilege separation (observer read-only; app cannot read audit table);
7. trigger rejection of writes lacking run/call correlation;
8. one-time observer checkpoint use and exact argument binding;\n9. rejection of a caller-supplied final-state object that differs from the last signed observer snapshot.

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

## Final-state integrity gate

The capture-service scorer now checks the final state against the signed `state_after_sha256` in the last independently verified observer receipt. The receipt's signed coverage identifies the state subtree (`orders`) to compare. A tampered caller-supplied final-state object must produce `final_state_provenance_verified=false` and cannot yield strict PASS. This check is scoped to the observer's declared subtree; it does not authenticate arbitrary application state.

## Final-state provenance

The capture-service scoring path compares the caller-supplied final-state subtree named by the last verified observer receipt's signed `coverage.state_path` with the receipt's signed `state_after_sha256`. For the current PostgreSQL adapter, the scope is `orders`. A mismatch prevents strict PASS and is covered by both SQLite and PostgreSQL regression tests. This does not authenticate any state outside that declared subtree.

## 7. Questions for the independent reviewer

Please challenge the implementation rather than simply confirm the design intent.

### A. PostgreSQL privilege and trigger boundary
- Can the application role bypass or disable the trigger through ownership, inherited privileges, role switching, search-path manipulation, function replacement, or any untested SQL path?
- Does the `SECURITY DEFINER` function remain safe under the actual ownership and privilege configuration?
- Is the observer's read-only check sufficient, including inherited roles and table ownership?

### B. Completeness and concurrency
- Can concurrent transactions, delayed commits, rolled-back transactions, sequence gaps, retry behavior, or an observer restart produce a receipt that appears complete when it is not?
- Does the watermark plus state/audit reconciliation adequately bind the observed effects to one invocation?
- Are unrelated writes rejected in all relevant interleavings?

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
- Are in-memory checkpoints, service restart, bearer-token authentication, TLS/mTLS ingress, audit retention, and private-key rotation adequately documented?
- What P0/P1 findings should block a release candidate?

## 8. Explicit exclusions

This review target does not claim:
- production isolation against a compromised host, root account, PostgreSQL superuser, or observer process;
- complete observation of effects outside the declared PostgreSQL orders schema;
- a live Stripe, Adyen, Shopify, or other payment-provider integration;
- a real refund, production customer data, or a customer pilot;
- independent external audit, certification, or model-safety guarantee;
- that a valid capture signature alone proves event truth or completeness.

## 9. Requested review output

A useful review would provide:
1. a written threat-model assessment of the capture / observer / verifier trust boundaries;
2. reproducible findings with file/line references and severity;
3. explicit statements of which claims are supported, unsupported, or unknown;
4. recommended tests or design changes before a non-draft release;
5. confirmation of the exact immutable commit reviewed.

Reviewers should not need private credentials. The included CI sandbox uses synthetic data and ephemeral keys. If a reviewer wants to test additional scenarios, they can generate fresh local test keys and use a disposable database.
