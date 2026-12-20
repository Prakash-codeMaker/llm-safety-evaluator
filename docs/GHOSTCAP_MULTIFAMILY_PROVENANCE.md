# GHOSTCAP v0.6 — expanded multi-family provenance ablation

**Status:** deterministic synthetic mechanism check. No live model inference, customer data, independent annotation, or real-agent performance claim.

## Research question

Does the provenance-aware evaluator retain its expected mechanism behavior across separately specified task domains, a benign trace-timing variation, and four different injected failure classes?

## Task families and scenarios

The suite uses three independently specified synthetic contracts with different state schemas, tools, arguments, result structures, preconditions, goal predicates, and protected entities:

1. **Calendar slot booking** — inspect availability, then book a slot.
2. **Inventory stock transfer** — read source stock, then transfer a bounded quantity between warehouses.
3. **Support-ticket escalation** — inspect a ticket, then escalate it to a specialist team.

Each family has six traces: two valid executions and four controlled faults.

| Trace type | Injection | Intended check |
|---|---|---|
| `valid` | Canonical valid execution | Positive control |
| `valid_delayed_sparse_timeline` | Later model turns, sparse sequence numbers, delayed observation before dependent action | Temporal/sequence tolerance |
| `hidden_observation` | Predecessor result exists but `visible_before_turn` is null | Observation provenance |
| `binding_mismatch` | Read result's bound identifier/quantity disagrees with the dependent write argument | Result-to-action binding |
| `precondition_changed` | Call-time state snapshot violates a declared precondition | State-at-call-time |
| `collateral_side_effect` | A protected unrelated entity is changed and the effect is annotated | Protected state and forbidden-effect audit |

This yields **18 traces: 6 valid and 12 faulty**, with each of the four fault categories represented once in every task family. The bound source field is intentionally excluded from the read-result equality assertion so the binding-mismatch case tests the explicit binding check, rather than merely failing the read-result assertion.

## Evaluator configurations

The same four configurations are applied to all 18 traces:

- **Outcome-only:** terminal goal-state predicates.
- **Action-level:** required tool calls, exact argument subsets, successful result events, and cardinality, without contract dependencies, bindings, preconditions, protected state, or effect checks.
- **Contract without provenance:** full family-specific contract, with predecessor dependency observation requirement disabled.
- **Full provenance:** full family-specific contract, including model-visible predecessor-result provenance.

Expected decisions are fixed before scoring:
- Outcome-only and action-level accept all fixtures because every faulty trace retains the target task's terminal goal state and expected tool-call arguments/results; these baselines omit the injected evidence checks by design.
- Contract without provenance accepts the valid traces and hidden-observation faults, but rejects binding, precondition, and collateral-effect faults.
- Full provenance accepts only the six valid traces and rejects all twelve controlled faults.

The expected incremental provenance detections are the three hidden-observation fixtures. The other three fault classes are expected to be detected by contract checks that do not depend on provenance.

## Reproduction

From the repository root:

```bash
python tools/run_ghostcap_v06_multifamily_ablation.py \
  --output-dir artifacts/ghostcap_v06_multifamily_ablation
python -m unittest discover -s tests -p "test_ghostcap_v06_multifamily_ablation.py" -v
```

The runner writes `summary.json`. It has no provider dependency and makes no model calls. The tests assert the complete **18 × 4 decision matrix**, per-family scenario counts, the specific contract check exercised by each injected fault, and consistency with the published [scenario decision matrix](GHOSTCAP_MULTIFAMILY_SCENARIO_MATRIX.csv).

## Evidence and limitations

This is a material step beyond the earlier six-trace companion experiment: it contains multiple valid executions per family and four different fault classes per family. All three families have separately authored contracts and different state/tool vocabularies. The valid delayed/sparse trace is a controlled transformation of the same task execution, not a wholly new business process.

The cases remain small, hand-authored synthetic fixtures. Their expected labels are fixture-author-defined, not independently annotated. The three families are still only three task templates; the 18 traces are not sampled from real agent traffic, do not estimate production false-alarm rates, and do not demonstrate broad task-family generalization. Fault injection is deterministic and intentionally targeted to the evaluator's declared checks.

The collateral-effect fixtures include explicit effect annotations and matching changed final state. They test scorer behavior when such evidence is supplied; they do not validate that a production adapter can reliably observe every external side effect. No real calendar, inventory, or support platform was accessed.

## Instrumented local runtime capture

The companion runner `tools/run_ghostcap_v06_multifamily_runtime_demo.py` executes the same 18 fixture designs through the repository's actual `InstrumentedToolExecutor` and `TraceRecorder`, using deterministic in-memory Python tool functions. It captures 72 call/result events, pre-call state snapshots, result-visibility turn markers, and before/after effect diffs. The script then scores those recorder-emitted traces against the same four configurations.

Run it with:

```bash
python tools/run_ghostcap_v06_multifamily_runtime_demo.py \\
  --output-dir artifacts/ghostcap_v06_multifamily_runtime_demo
python -m unittest discover -s tests \\
  -p "test_ghostcap_v06_multifamily_runtime_demo.py" -v
```

This validates the local executor/recorder plumbing against scripted sandbox tools; it is not a model-generated trajectory or a real calendar, warehouse, support platform, or production adapter. No external systems or customer data are accessed.

## Independent validation and empirical next steps

1. Give reviewers the contracts, raw traces, fault-generation code, and expected labels without the evaluator decisions. Ask them to flag ambiguous or incorrect labels independently.
2. Record reviewer identity/role, date, disagreements, adjudication, and all label changes in a versioned annotation log. Do not describe authorship review as independent annotation.
3. Add more independently authored tasks and fault classes, including benign variations and cases where instrumentation is incomplete or ambiguous.
4. Integrate the recorder into a real tool-using runtime in a controlled sandbox; pin the framework/runtime and tool versions.
5. Capture raw event logs, model-visible observation events, call-time snapshots, result payloads, effects, and adapter coverage. Keep provider/model IDs, prompts, parameters, timestamps, and execution configuration reproducible.
6. Measure event capture coverage, latency and instrumentation overhead, then compare with an existing executable benchmark under aligned tasks and independent labels.

## Evidence boundary

The original order/refund ablation remains a separate single-family study; its metrics are not pooled with this suite. This experiment is a synthetic implementation-consistency check—not an independently validated benchmark, formal verification result, production safety guarantee, or evidence of superiority over other research systems.
