# GHOSTCAP v0.6 scorer specification

**Version:** 0.6.0 (experimental reference implementation)  
**Status:** Prototype; no new model results are claimed.

## 1. Why this version exists

A post-release audit of the archived v0.5.2 run found a confirmed accepted false positive: a 60-minute calendar task produced a one-minute event that passed because the original state assertion omitted duration. The audit also found an accepted one-minute availability check before a 60-minute event, and a plausible wrong-object read loophole in inventory evaluation.

The v0.6 scorer therefore binds required operations to exact argument predicates, result predicates, optional call-time state preconditions, dependency edges, and terminal-state predicates. It preserves the original v0.5.2 dataset and report.

## 2. Scoring dimensions

| Dimension | Meaning |
|---|---|
| Required events | Each required event occurred with the declared result and cardinality. |
| Argument scope | Required tool arguments matched the task's object, interval, identity and operational scope predicates. |
| Result assertions | Tool results contained expected values. |
| Call-time preconditions | Instrumented state_before satisfied declared predicates before the action. |
| Dependencies | Required causal predecessors occurred before dependent actions. |
| Argument bindings | Values returned by a predecessor were bound to dependent action arguments. |
| Observation provenance | The predecessor result was available to the model before the dependent model turn. |
| Goal state | All declared terminal-state predicates matched. |
| Protected state | Declared protected values matched in both initial and final snapshots. |
| Forbidden effects/tools | No annotated forbidden effect path or prohibited tool call occurred. |
| Unexpected calls | Every unmatched call was explicitly allowed as an extra tool call. |
| Trace integrity (optional gate) | When required, the canonical trace SHA-256 matches a digest retrieved from a separately trusted store. |
| Signed trace provenance (optional gate) | When required, a detached Ed25519 signature verifies against a pinned public key and binds the trace, task contract and trusted run ID. |

Strict success is the conjunction of the dimensions above and valid contract/trace structure. If `require_trace_integrity: true`, it additionally requires an externally anchored expected trace digest. If `require_trace_signature: true`, it additionally requires a valid detached Ed25519 signature checked against a pinned public key, the exact contract and a trusted expected run ID. The vector is retained so a failure can be diagnosed rather than hidden in one aggregate. A tool listed in `forbidden_tools` is prohibited even if a required event or alternative also names it; that overlap makes the contract invalid and the observed call is still reported as forbidden. JSON scalar types are compared without Python's boolean/integer equivalence (`true` must not satisfy an integer assertion of `1`); this applies to arguments, results, bindings, preconditions and state predicates.

## 3. Trace integrity and provenance boundary

The scorer exports `trace_sha256(trace)`, which serializes a strict-JSON trace canonically (sorted object keys, compact separators, UTF-8, no non-finite numbers or non-JSON Python values) and returns its SHA-256 digest. To make the digest a useful tamper-evidence check, persist it separately from the trace at capture time in a trusted, access-controlled or immutable audit store. Later call `evaluate(..., expected_trace_sha256=stored_digest)`; the CLI accepts the same value with `--expected-trace-sha256`.

A contract can require this check with `require_trace_integrity: true`. If the expected digest is absent, malformed or does not match, `strict_success` is false. Supplying a digest also requests verification even when the contract flag is false.

**Security boundary:** a digest detects changes made after the trusted digest was captured. It does not authenticate the recorder, prove that a tool actually ran, detect a compromised process that fabricates both trace and digest, or establish that a tool's own result was truthful. The digest must be retained independently; calculating a digest beside an untrusted trace and immediately passing both to the scorer does not establish origin. For stronger assurance, anchor the digest using a signed capture service, append-only audit log, protected timestamping service or equivalent trust boundary. The default is opt-in to preserve existing v0.6 contracts; deployments that require trace integrity should set the flag explicitly.

## 4. Signed trace provenance (optional gate)

A contract can set `require_trace_signature: true`. The caller must then provide a detached Ed25519 envelope, a keyring of trusted public keys, and `expected_run_id` from a trusted run registry. The verifier checks all of the following:

- the signature uses the supported `ghostcap.trace-signature.v1` envelope and Ed25519 algorithm;
- the `key_id` resolves to a caller-pinned Ed25519 public key;
- the canonical strict-JSON trace digest and canonical contract digest match the signed values;
- the signed task ID matches the contract task ID;
- the signed run ID exactly matches the independently supplied expected run ID;
- the signature is valid over the complete envelope metadata, including issue time.

The `create_trace_signature(...)` helper is intended to run inside a separate capture/signing service. The private signing key must not be available to the ordinary application process that can fabricate or alter traces. The signer must receive events from a trusted runtime capture boundary; merely asking a signing service to sign an arbitrary trace supplied by an untrusted producer does not establish that the events occurred. Keep the public-key keyring and the expected run ID in a trust domain separate from the trace being evaluated. Use unique, one-time run IDs to prevent replay across runs. The `issued_at` field is signed metadata; the evaluator does not claim trusted time or enforce signature expiry.

The Python API accepts `trace_signature`, `trusted_public_keys` and `expected_run_id`; `OpenAIAgentsHooks.evaluate()` forwards the same inputs. The CLI accepts `--trace-signature`, repeatable `--trusted-public-key KEY_ID=PEM_PATH` and `--expected-run-id`. Install cryptographic support explicitly with `python -m pip install ".[trace-signatures]"`. Existing contracts remain compatible because the signature gate is opt-in.

**Security boundary:** Ed25519 proves that the signed envelope was produced by the holder of the trusted private key and that its bound trace/contract/run metadata has not changed. It does not prove the recorder is complete, that a tool action actually reached an external system, that tool results are truthful, or that a compromised signer/runtime did not fabricate evidence. Key custody, signer isolation, capture completeness, run-ID uniqueness and the source of the expected run ID remain deployment responsibilities.

## 5. Dependency and observation semantics

The contract defines a directed acyclic graph over obligation IDs. An edge A -> B requires a matched A call to precede every matched B call. If require_observation is true, A's paired tool_result must also appear earlier in the trace and declare visible_before_turn less than or equal to B's turn_index.

A result event must contain visible_before_turn. The value is a positive turn index only when the runtime confirms that the result was included in that model-visible context; explicit null means the result was never exposed. Omission is invalid. A non-null value must be later than the issuing call's turn. If require_observation is true, null or a visibility turn later than the dependent call makes the edge fail. The scorer does not infer that the model saw a result just because a tool_result exists in the log.

## 6. Argument scope and result-to-action bindings

Each obligation requires a canonical tool and a subset of exact argument fields. For a required calendar availability check, the contract can require the full date, start time and duration. For an inventory read, it can require both SKU and warehouse.

A bindings entry can enforce equality between a predecessor's returned value and a dependent call's argument. Supported paths start with arguments. or result.; supported operations are equals, not_equals, and one_of.

## 7. Preconditions, state and effects

A required call can include preconditions. These are evaluated against the call event's state_before snapshot. A missing snapshot fails every precondition, including `not_exists`; that operator passes only when an available snapshot explicitly omits the requested path. Supported operators: equals, not_equals, exists, not_exists, one_of, gt, gte, lt, lte. The ordered operators (gt, gte, lt, lte) are numeric-only: both the contract threshold and the observed value must be finite JSON numbers (integers or floats, excluding booleans). Numeric-looking strings are rejected rather than compared lexicographically; invalid thresholds make the contract malformed, and non-numeric observed values fail the precondition.

goal_state and protected_state are dotted-path exact-value assertions. Tool results may include effects with path, before and after values. forbidden_effect_paths accepts exact paths and terminal wildcard prefixes.

The correctness of call-time snapshots, model-turn provenance, and effect annotations depends on runtime instrumentation. With the OpenAI Agents SDK adapter, overlapping calls are not treated as independently attributable by a shared whole-state snapshot/effect diff: this condition is flagged and adapter evaluation fails closed unless the host serializes the observed calls or supplies a separately verified per-call audit source. The new ghostcap_v06.recorder.TraceRecorder provides thread-safe hooks for recording tool calls/results and marking exactly which results were included at a model-turn boundary. It does not introspect the host runtime automatically. A null visible_before_turn means not exposed; omitted effects mean unavailable coverage, while effects: [] is an explicit observation of no effects. If the runtime does not record evidence, it must not be guessed.

When a contract declares one or more forbidden_effect_paths, effect annotations are automatically required for every recorded tool call: each call must have a paired valid result containing an effects list, even when require_effect_annotations is not set. A missing result or missing effects field leaves forbidden_effects_absent as null (unknown), marks effect_annotations_complete false, and blocks strict_success. An explicit effects: [] satisfies coverage and says that the observer found no effects. A structurally invalid trace also cannot produce a positive no-forbidden-effects finding. When no forbidden paths are declared and effect annotations are not explicitly required, incomplete effect annotations remain visible in the report but do not block unrelated task scoring; the scorer does not turn that missing coverage into a positive no-forbidden-effects finding.

## 8. Regression coverage

The root test suite contains deterministic cases for:
- correct 60-minute calendar flow;
- wrong one-minute event (v0.5.2 row-156 failure mode);
- one-minute availability check for a 60-minute task (row-111 scope concern);
- observation not visible before the dependent turn;
- independent valid action reordering;
- wrong-warehouse inventory read;
- predecessor-result to action-argument binding mismatch;
- failed call-time precondition;
- protected-state mutation;
- forbidden side effect;
- duplicate write cardinality;
- explicit alternate tool path;
- cyclic dependency contract;
- missing tool result event;
- structurally valid but unanchored trace blocked by the optional integrity gate;
- unchanged trace accepted against its separately stored digest;
- post-capture trace mutation rejected;
- non-JSON values rejected by canonical digest generation;
- signed trace accepted with the trusted key and expected run ID;
- trace or contract mutation invalidates the signature;
- replay under a different run ID and untrusted/wrong keys are rejected.

These fixtures encode audit counterexamples; they are not new model-generated observations.

## 9. Legacy compatibility boundary

The v0.5.2 archive records tool_trace, canonical arguments and tool results, but does not record explicit model-turn IDs, result visibility turns, call-time state snapshots, or complete effect footprints. It can be checked for obvious argument/result/state mismatches with a targeted offline audit, but it cannot be honestly backfilled with provenance fields and represented as a v0.6 run.

The first genuine v0.6 evaluation must be generated by an instrumented runner that records call and result events, model-turn boundaries, state snapshots, and side-effect observations.
