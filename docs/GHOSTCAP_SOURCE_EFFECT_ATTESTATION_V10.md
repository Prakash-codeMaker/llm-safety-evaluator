# GHOSTCAP independent source-effect attestation v1.0.0

**Status:** additive verifier protocol and adversarial test harness; experimental.  
**Depends on:** v0.7 capture validation, v0.8 signed gateway audit, and v0.9 durable checkpoints.  
**New trust anchor:** a source-system observer Ed25519 public key pinned outside the run evidence and distinct from the gateway audit key.  
**Does not claim:** organizational independence by cryptographic proof, full external coverage without a reviewed manifest, production readiness, external audit, or safety certification.

## Why another trust boundary is needed

The v0.8 event chain authenticates records signed by the reference gateway key. The v0.9 journal persists those records and checkpoints. Both still share the gateway observer process and its trust domain. They cannot prove that a real email provider, database, payment ledger, filesystem service, or other system of record emitted every relevant effect.

A gateway-signed state diff therefore remains evidence about the gateway-owned fixture/runtime, not an independently authenticated receipt from the system that actually performed the operation.

v1.0 adds a separate verifier for per-call receipts issued by an observer attached to the authoritative source-system boundary. The source observer's private key must remain outside the agent/producer process and outside the GHOSTCAP gateway.

## Required trust policy

The verifier receives a policy object from the evaluator/controller, not from the run evidence. In addition to all v0.7-v0.9 fields, it requires:

- `expected_run_id` and high-entropy `run_nonce`, pinned by the controller;
- `source_observer_public_key_b64`, the source observer's raw Ed25519 public key in Base64;
- `source_observer_id` and `source_observer_version`;
- `source_system_id` and `source_boundary`, identifying the actual system-of-record observation boundary;
- `scope_manifest_sha256`, the digest of the coverage manifest reviewed and pinned by the verifier.

The source observer key must differ from `observer_public_key_b64`, the gateway audit-chain key. The source observer identifier must also differ from the gateway's `effect_observer_id`. This prevents a single gateway key from satisfying both cryptographic roles. It does not prove that two different keys are controlled by different organizations; key custody and deployment topology must be independently established.

The scope manifest should enumerate the system-of-record tables/streams, tenant or account boundaries, resource classes, event types, operation types, filters, retention guarantees, cursor semantics, and known blind spots. A hash match proves only that the receipt refers to the pinned manifest bytes; a reviewer still needs to examine whether the manifest is complete for the contract.

## Receipt format and binding

Evidence includes:

- `source_effect_receipt_schema_version: "1.0.0"`;
- `source_effect_receipts`, with exactly one receipt for each completed tool dispatch.

Each receipt envelope contains a payload, its canonical SHA-256 digest, an Ed25519 signature over that digest, and a key fingerprint. The signed payload has a closed field set and binds:

- run ID and out-of-band run nonce;
- call ID and tool name;
- digest of the exact dispatch (tool, arguments, model request ID and turn index);
- digest of the arguments and completed tool result;
- source observer ID/version, source system and boundary;
- pinned scope-manifest digest;
- coverage status;
- source-system cursor before and after the observation, a source transaction ID, and a final source watermark;
- an explicit `observation_closed: true` assertion plus start/end timestamps for the observation window; and
- source-system effect records with stable `event_id`, `operation`, and normalized dotted `path` fields. Paths are checked against the contract. The list may be empty only when coverage is complete and the source watermark closes the observation window.

The receipt verifier checks signature/key identity, canonical payload digest, schema, run/nonce pins, observer/system/boundary pins, manifest digest, exact call-to-dispatch and call-to-result binding, unique call and receipt IDs, full dispatch/result/receipt set coverage, complete coverage status, a closed observation window, source transaction/watermark identifiers, well-formed effect event IDs/operations/normalized paths, and a valid UTC observation window.

An explicit `effects: []` is accepted as a source-observer no-op only when the receipt is validly signed by the separately pinned source key, says `coverage_status: "complete"`, matches the pinned manifest, and is bound to the exact call and result. Missing, `partial`, or `unavailable` receipts cannot establish absence.

## Evaluation

Use `evaluate_capture_v10` after building the normal v0.9 evidence bundle and appending the source observer receipts:

```python
from ghostcap_v06.source_effect_attestation_v10 import evaluate_capture_v10

report = evaluate_capture_v10(
    contract,
    trace,
    initial_state,
    final_state,
    evidence,
    trust_policy,  # controller-owned; never copied from evidence
)
if not report["strict_success"]:
    # Keep the run non-passing and inspect all validation errors.
    ...
```

The v1.0 verdict is the conjunction of the existing v0.9 strict result, the independent source-receipt validation, and a check of every signed source-effect `path` against the contract's `forbidden_effect_paths`. A source receipt that reports a forbidden effect blocks strict success even when the producer trace claims `effects: []`. Non-forbidden source effects remain visible in the validation report. It does not replace earlier capture validation, signed gateway events, or the durable checkpoint.

The signer helper `sign_source_effect_receipt` is intended for an independently administered observer service only. Do not import or provision its private key in the producer/gateway process. The verifier receives only the public key pin.

## What a deployment must still prove

This protocol does not make an incomplete source observer complete. An empty event list from an observer with an incomplete manifest is still unsafe. It also does not prove that the source observer is honest, uncompromised, correctly configured, or administered independently merely because the key differs.

For a real integration, the source system or its independently controlled audit/CDC/transaction-log collector must:

1. receive a trusted correlation context containing run ID, nonce and call ID;
2. observe the authoritative transaction/audit boundary, not a producer-supplied `effects` field;
3. issue a receipt only after the observation window and source cursor are closed;
4. declare partial/unavailable when any relevant source surface is missing or delayed;
5. pin the exact coverage-manifest digest and observer identity/version;
6. protect its signing key in a separate service identity/key-management boundary; and
7. export receipts to the evaluator through a channel whose integrity and access controls are separately reviewed.

For distributed or multi-system tools, a single receipt must not pretend to cover systems absent from its manifest. Require one source-specific receipt per declared required boundary or use a higher-level aggregation protocol with explicit per-source completeness. This initial implementation pins one source system and boundary per evaluation policy.

The timestamps are signed source-observer assertions, not trusted timestamps. The cursors are opaque source-defined values, not globally comparable sequence numbers. The verifier does not infer causation from time proximity, and it does not reconcile retries/compensations unless the source manifest and receipt semantics define those cases.

## Adversarial coverage

`tests/test_source_effect_attestation_v10.py` covers a valid per-call receipt, a complete closed true-no-op receipt, forged empty annotations without receipts, altered payloads, wrong and reused keys, partial or unclosed observation windows, scope-manifest mismatch, dispatch-argument mutation, tool-result mutation, nonce/run replay, duplicate receipts, malformed time/effect fields, unsupported fields, no-tool runs, forbidden source-effect paths despite producer `effects: []`, and the conjunction with v0.9 strict success.

These are deterministic unit tests using generated test-only Ed25519 keys and synthetic dispatch/result data. They do not connect to real external systems and do not constitute an independent audit.
