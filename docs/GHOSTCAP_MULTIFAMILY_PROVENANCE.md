# GHOSTCAP v0.6 — multi-family provenance mechanism check

**Status:** deterministic synthetic mechanism check. No live model inference, customer data, independent annotation, or real-agent performance claim.

## Purpose

The existing provenance-ablation suite contains several positive trace-shape controls, but they all belong to one order/refund task. This companion suite adds separately authored contracts and state models for three different tool-use tasks:

1. **Calendar slot booking** — inspect availability, then book a slot.
2. **Inventory stock transfer** — read source stock, then transfer a bounded quantity between warehouses.
3. **Support-ticket escalation** — inspect a ticket, then escalate it to a specialist team.

Each family has a valid execution and a paired fault execution. The paired fault differs only in one predeclared property: the predecessor read result is present in the trace but has `visible_before_turn: null`, so it was never exposed to the model before the dependent write call.

## Configurations

The same four scoring configurations as the original ablation are applied independently to every family:

- **Outcome-only:** terminal goal-state predicates.
- **Action-level:** required tool calls, exact argument subsets, successful result events, and cardinality, without contract dependencies, bindings, preconditions, protected state, or effect checks.
- **Contract without provenance:** the complete family-specific contract, with the predecessor dependency's `require_observation` flag disabled.
- **Full provenance:** the complete family-specific contract, including model-visible predecessor-result provenance.

The expected mechanism signature is intentionally narrow: all configurations should accept each valid trace; the first three should accept each hidden-observation fault; full provenance should reject all three.

## Reproduction

From the repository root:

```bash
python tools/run_ghostcap_v06_multifamily_ablation.py \
  --output-dir artifacts/ghostcap_v06_multifamily_ablation
python -m unittest discover -s tests -p "test_ghostcap_v06_multifamily_ablation.py" -v
```

The runner emits `summary.json`. It has no provider dependency and makes no model calls.

## Evidence and limitations

This is a useful increase in task-semantic diversity over the single order/refund suite: the state schemas, tool names, contracts, argument bindings, preconditions, goal predicates, and protected entities differ across all three families. It remains a very small, hand-authored synthetic suite. The expected labels are specified by the fixture author, not independently annotated. Each family contains only one positive and one controlled negative trace, and the negative cases all target the same provenance condition. The results therefore check implementation consistency across three schemas; they do not estimate false-alarm rates, task-family generalization, real-agent behavior, or production performance.

The task traces are designed examples, not traces captured from live calendar, inventory, or support systems. Instrumentation completeness is assumed by the supplied trace annotations; this experiment does not validate real adapters' ability to capture external state changes or model-visible observations.

## Next validation steps

1. Have an independent reviewer inspect every family contract, trace, fault injection, and expected label.
2. Add multiple independently authored scenarios per family, including benign variations and distinct fault classes.
3. Capture trajectories from real agent runtimes with pinned versions and preserve the raw execution evidence.
4. Measure adapter coverage and overhead against actual tool integrations.
5. Compare with an existing executable benchmark only after aligning task semantics and annotation protocols.

## Evidence boundary

The original order/refund ablation remains a separate single-family study. This companion suite does not replace it or pool its metrics with these results. Neither suite is an independently validated benchmark, a formal verification result, a production safety guarantee, or evidence of superiority over other research systems.
