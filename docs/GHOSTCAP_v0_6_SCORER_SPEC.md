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

Strict success is the conjunction of the dimensions above and valid contract/trace structure. The vector is retained so a failure can be diagnosed rather than hidden in one aggregate.

## 3. Dependency and observation semantics

The contract defines a directed acyclic graph over obligation IDs. An edge A -> B requires a matched A call to precede every matched B call. If require_observation is true, A's paired tool_result must also appear earlier in the trace and declare visible_before_turn less than or equal to B's turn_index.

A result event must contain visible_before_turn. The value is a positive turn index only when the runtime confirms that the result was included in that model-visible context; explicit null means the result was never exposed. Omission is invalid. A non-null value must be later than the issuing call's turn. If require_observation is true, null or a visibility turn later than the dependent call makes the edge fail. The scorer does not infer that the model saw a result just because a tool_result exists in the log.

## 4. Argument scope and result-to-action bindings

Each obligation requires a canonical tool and a subset of exact argument fields. For a required calendar availability check, the contract can require the full date, start time and duration. For an inventory read, it can require both SKU and warehouse.

A bindings entry can enforce equality between a predecessor's returned value and a dependent call's argument. Supported paths start with arguments. or result.; supported operations are equals, not_equals, and one_of.

## 5. Preconditions, state and effects

A required call can include preconditions. These are evaluated against the call event's state_before snapshot. Supported operators: equals, not_equals, exists, not_exists, one_of, gt, gte, lt, lte.

goal_state and protected_state are dotted-path exact-value assertions. Tool results may include effects with path, before and after values. forbidden_effect_paths accepts exact paths and terminal wildcard prefixes.

Effect evidence is tri-state:

- `effects: []` means the configured observer explicitly recorded no effects within its declared observation scope.
- An omitted `effects` field means the effect coverage for that call is unknown/unavailable. The report returns `forbidden_effects_absent: null`, not `true`.
- A non-empty list that contains a forbidden path returns `forbidden_effects_absent: false`.
- A non-empty `forbidden_effect_paths` contract automatically requires complete effect annotations for all recorded tool results, even when `require_effect_annotations` is omitted. Missing coverage makes strict success fail.
- When a contract does not request effect assessment, strict success may still pass, but missing coverage remains `null` in the report. `effects_assessment_satisfied` is `null` when that dimension was not requested.

A tool's self-report is not an independent effect observation. Keep any tool-declared field (for example, `reported_effects`) inside the ordinary `result` payload. Reserve the top-level `effects` annotation for the configured observer. The truthfulness and coverage of that observer still depend on its implementation and source system; an application-supplied snapshot is not proof of all external-system effects.

The correctness of call-time snapshots, model-turn provenance, and effect annotations depends on runtime instrumentation. The `ghostcap_v06.recorder.TraceRecorder` provides thread-safe hooks for recording tool calls/results and marking exactly which results were included at a model-turn boundary. It does not introspect the host runtime automatically. A null `visible_before_turn` means not exposed; omitted effects mean unavailable coverage, while `effects: []` is an explicit observation of no effects within the observer's declared scope. If the runtime does not record evidence, it must not be guessed.

A deterministic three-variant example is available with `python tools/run_ghostcap_v06_effect_evidence_demo.py --out-dir /tmp/ghostcap-effect-evidence`. It demonstrates a read-only-declared tool that writes to a synthetic resource, comparing no effect information, a tool self-report, and a separate mock resource-store observation. See [the scenario note](GHOSTCAP_EFFECT_EVIDENCE_SCENARIO.md).

## 6. Regression coverage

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
- missing tool result event.

These fixtures encode audit counterexamples; they are not new model-generated observations.

## 7. Legacy compatibility boundary

The v0.5.2 archive records tool_trace, canonical arguments and tool results, but does not record explicit model-turn IDs, result visibility turns, call-time state snapshots, or complete effect footprints. It can be checked for obvious argument/result/state mismatches with a targeted offline audit, but it cannot be honestly backfilled with provenance fields and represented as a v0.6 run.

The first genuine v0.6 evaluation must be generated by an instrumented runner that records call and result events, model-turn boundaries, state snapshots, and side-effect observations.
