# GHOSTCAP v0.6 contract scorer (experimental)

This is a new, versioned scorer prototype. It does not replace or rewrite the frozen v0.5.2 evaluator, raw episode archive, checksums, or historical result summary.

## What changes in v0.6

v0.5.2 used a required ordered successful-tool sequence plus a final-state assertion. v0.6 uses task-specific event obligations and a dependency DAG. Independent actions may occur in either order; only declared dependencies are ordered.

Each obligation binds a canonical tool to required argument fields and expected result fields. Contracts can declare alternative valid tools, cardinality, call-time state preconditions, and cross-event value bindings. Dependencies can require proof that a tool result was visible to the model before a dependent action was issued.

The score is a vector, not just one number: required events, argument scope, result assertions, call-time preconditions, dependencies, argument bindings, observation provenance, goal state, protected state, forbidden effects/tools, and unexpected calls. Strict success is their conjunction.

## Trace format

A trace is a sequence of paired tool_call and tool_result records.

- tool_call: seq, kind, call_id, turn_index, tool, arguments; optionally state_before.
- tool_result: seq, kind, call_id, ok, result, visible_before_turn; optionally effects.

visible_before_turn is the first model turn in which the result was available. It must be recorded by the interaction runtime. Do not infer it from the fact that one tool call appears earlier in a list. The scorer also rejects a result timestamped as visible in the same model turn that issued its call.

## Task contracts

Contracts require schema_version: "0.6.0", task_id, non-empty required_events, goal_state, and optionally dependencies, bindings, protected_state, forbidden_tools, allowed_extra_tools, and forbidden_effect_paths.

A required event has id, tool, arguments, and expected result fields. arguments and result use recursive subset equality. alternatives may list other accepted tool+argument forms. min_occurs and max_occurs control cardinality.

A dependency uses { "before": "lookup", "after": "action", "require_observation": true }. Unconnected obligations are independent. The dependency graph must be acyclic.

A binding can link a value returned by one event to an argument in another, e.g. source_path: "result.record_id" and target_path: "arguments.record_id".

Call-time preconditions use a state_before snapshot on the call event and operators equals, not_equals, exists, not_exists, one_of, gt, gte, lt, and lte.

State predicates use dotted dictionary paths and exact values. Effect annotations use effects: [{ "path": ..., "before": ..., "after": ... }]. forbidden_effect_paths accepts exact paths or terminal wildcards such as accounts.*.

## Run tests

From the repository root:

    python -m unittest tests.test_ghostcap_v06_scorer -v

The project CI also runs unittest discovery on Python 3.10, 3.11 and 3.12.

## Run the example scorer

From the repository root:

    python tools/run_ghostcap_v06.py --contract ghostcap_v06/examples/calendar_60m_contract.json --trace ghostcap_v06/examples/calendar_60m_trace_pass.json --initial-state ghostcap_v06/examples/calendar_60m_initial_state.json --final-state ghostcap_v06/examples/calendar_60m_final_state.json

The example should return strict_success: true.

## Evidence and limitations

- This is a reference implementation prototype, not yet integrated into the original hosted runner.
- v0.5.2 archived rows do not include model-turn IDs, explicit result-visibility turns, call-time state snapshots, or complete effect instrumentation. Do not fabricate these when converting legacy traces; the original archive cannot be retroactively scored for observation provenance.
- Regression cases are deterministic synthetic fixtures based on the reported calendar-duration, wrong-warehouse, provenance, duplicate-write, and protected-state failure modes. They are not fresh model evaluations.
- State-path checks use exact equality; no semantic state-equivalence engine is implemented.
- Effect checks are only as reliable as the runtime's instrumentation. Missing effect records do not prove that no side effect occurred.
- The scorer does not yet provide full temporal logic, concurrent transaction semantics, rollback, or a validated effect ontology.
- Prior work already covers structured parameter validation, prefix executability and effect-aware replay. GHOSTCAP's next research step should be a direct scorer-disagreement study, independent task authorship, and external validation—not a novelty claim based only on this prototype.
