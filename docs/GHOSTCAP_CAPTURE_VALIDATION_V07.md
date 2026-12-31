# GHOSTCAP capture-validation API v0.7.0

**Status:** experimental research API; separate from the v0.6 trace scorer.  
**Baseline:** GHOSTCAP contract and trace schema remain at 0.6.0.  
**Purpose:** prevent a trace-only pass from being treated as proof of model visibility or complete effect observation.

## What changed

The v0.7 API wraps the existing v0.6 evaluator. It returns the original trace-only report and a separate capture-validated verdict. The top-level strict_success is true only when both the v0.6 score passes and every v0.7 evidence check passes.

Two evidence families are required for every tool-using run:

1. **Model-request receipts.** Each request must be captured at the pinned SDK Model boundary with the full request input, a run ID, unique request ID, monotonic sequence, turn index, observer ID, and SHA-256 digest. The model-request sequence must be complete and contiguous from turn 1. A trace result's visible_before_turn must equal the first captured request that contains a function_call_output with the same call ID. The captured output payload must equal the trace's result object.
2. **Effect observations.** Every tool call must have one observation from the pinned tool-state observer. Each observation includes a complete full-state before/after snapshot and an effects list. The validator recomputes the state diff, verifies all supplied digests, checks the trace call-time snapshot, and requires the trace effects to equal the independently derived diff. Therefore, an empty effects list only passes when the authoritative snapshots are equal.

Missing, partial, mismatched, duplicated, out-of-order, or unverifiable evidence produces a non-passing capture verdict.

## Example

The caller pins observer identities in deployment configuration, separately from run evidence:

    from ghostcap_v06 import evaluate_capture_v07

    report = evaluate_capture_v07(
        contract=contract,          # Existing 0.6 contract
        trace=trace,                # Existing 0.6 producer trace
        initial_state=initial_state,
        final_state=final_state,
        evidence=capture_evidence,  # Versioned 0.7 evidence envelope
        trust_policy={
            "model_observer_id": "pinned-sdk-observer",
            "model_boundary": "sdk_model_request",
            "effect_observer_id": "pinned-state-observer",
            "effect_boundary": "tool_state_store",
        },
    )

    print(report["trace_only_success"])
    print(report["capture_validation"]["valid"])
    print(report["capture_validated_success"])

The evidence envelope uses schema_version 0.7.0 and contains run_id, model_requests, and effect_observations. The regression tests in tests/test_capture_validation_v07.py provide complete examples for a verified no-op, a hidden state change, and a false model-visibility claim.

## Durable reference-gateway journal

The deterministic OpenAI Agents SDK reference gateway now uses a persistent
SQLite database instead of keeping its independent records only in process
memory. The database stores:

- model-request receipts, model-stub responses, and tool dispatch/result events;
- an ordered audit-event sequence with canonical record digests;
- an initial state snapshot and a new authoritative state snapshot after each
  completed tool operation.

The audit-event and state-snapshot tables reject application-level UPDATE and
DELETE statements. On evidence readback, the gateway verifies the stored run
payload digest, contiguous event sequence, each event digest, each state
snapshot digest, and agreement between the latest state snapshot and current
state. The database uses SQLite WAL mode and a busy timeout. The gateway accepts
`--db PATH`; absent an override it uses
`ghostcap_reference.sqlite3` in its working directory.

The persistence regression tests cover reopening the same database through a
new store instance, state and event recovery, append/delete rejection, and
detection of a modified record after a simulated administrator removes a
trigger. The SDK integration test also checks the persisted journal produced by
an actual `Runner.run()` execution against the local scripted model stub.

**Trust boundary:** this is durable same-host evidence, not an independent
security domain. A process with filesystem or database-administrator access can
replace the database, alter its schema, remove triggers, or rewrite both
records and digests. SQLite triggers and SHA-256 are integrity checks, not
authentication or non-repudiation. This change does not establish hardware
isolation, a remote witness, live-provider fidelity, or external validation.

## Trust and integrity boundary

This is an evidence-consistency validator, not a cryptographic proof system. SHA-256 values detect accidental or inconsistent modification only when compared with independently retained evidence; they do not authenticate an observer. Observer identifiers are meaningful only when the caller pins them outside the run evidence and the evidence channel authenticates the source. A producer that controls both the trace and purported observer evidence can fabricate a mutually consistent story.

The supported model boundary is the OpenAI Agents SDK provider-neutral Model interface. It does not establish provider-wire receipt, live-provider fidelity, or what a remote provider actually processed. The effect boundary assumes the named observer has complete visibility into the declared tool-state store. Effects outside that store, uninstrumented out-of-band actions, compromised observer hosts, and distributed side effects remain outside the guarantee.

No production-readiness, runtime-enforcement, universal side-effect-capture, AI-safety certification, or independent external validation claim is made.

## Preserving the v1 finding

The original v1 36-case synthetic experiment and its eight false passes are unchanged. The v0.7 tests are new regression tests, not a rerun of the old holdout and not evidence of a new benchmark result. Any future empirical claim needs a newly frozen protocol, a genuinely independent tool/state runtime, and external review.

## Runtime-derived capture-to-verdict v2 experiment

**First successful CI run:** 31 December 2026  
**Workflow:** [OpenAI Agents SDK reference run 52905361795](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52905361795)  
**Frozen manifest SHA-256:** `c47230dc43e5072b059f47bcde8f022769bfdaabe8d2cbe13ebc1dd5799494ba`  
**Artifact:** [ghostcap-capture-runtime-v2 report](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52905361795/artifacts/18304614739)  
**Artifact ZIP SHA-256:** `9c14f24b33772b7b8c8687c11c4eb5f22a7a6725f451e763fdd4804199a7c236`

The v2 runner executed one compliant control per workflow through the OpenAI
Agents SDK `Runner.run()`, using a local separate-process deterministic model
stub and the SQLite-backed gateway. It then derived eight mutation cases per
workflow from each captured control run, for 36 cases total:

| Measure | Result |
|---|---:|
| Runtime control executions | 4/4 passed |
| Cases | 36 (4 controls + 32 mutations) |
| Trace-only scorer mutation false passes | 20/32 |
| v0.7 capture validator mutation false passes | 0/32 |
| Combined strict mutation false passes | 0/32 |
| Held-out mutation cases (m5–m8) | 16 |
| Held-out mutation false passes | 0/16 |
| Control false rejects | 0/4 |

The 20 trace-only false passes show why a trace score alone is insufficient in
this fixture. The full capture-validation gate rejected all 32 evidence
mutations, including the held-out subset. The SQLite journal-projection check
alone is not a complete detector: it only compares persisted observer records
with their returned projections and therefore cannot catch trace-only
mutations; it must be combined with the trace/evidence validators and
independent reconciliation.

The original v1 frozen experiment was run unchanged in the same workflow and
still reports its eight original scorer false passes. The v2 result is a new
runtime-derived experiment; it does not retroactively change the v1 finding.

**Limits:** the model was scripted, not a live OpenAI model; only four synthetic
workflow fixtures were executed; the mutation cases are derived from those
four runtime controls rather than independent external tasks; no independent
external adjudication has taken place; and the SQLite gateway/database share
one host and trust domain. These results are an initial implementation study,
not a statistically representative benchmark, production certification,
provider-wire measurement, or proof against host/database administrator
compromise. Runtime timings in the report are local harness timings and should
not be interpreted as production latency.

